"""섹션 플래너 — topic·보고서 종류로 목차(SectionPlan)를 LLM으로 설계 (생성만, 판정 없음).

research 앞에서 실행된다: 목차가 웹 수집(ResearchSpec.outline)의 입력이 되므로
자료 수집보다 먼저 만들어져야 수집 품질이 산다. 출력은 JSON 매니페스트로 받아
SectionPlan으로 검증한다. 파싱 실패·빈 목차는 ValueError — 호출부(파이프라인)가
실패로 처리하고, 사람은 재실행으로 복구한다.

report_type이 프리셋 카탈로그(src.prompts)의 키면 toc_system 역할 프롬프트와
프리셋 골격(챕터 구조·서술 방향)을 주입해 주제 특화 목차를 설계하고, 섹션별
담당 분석 에이전트를 프리셋에서 결정적으로 배정한다. 카탈로그에 없는 값이면
기존 자유 목차 설계로 동작한다.

무한성 캡: 섹션 수는 MAX_SECTIONS로 상한. 모델이 과대 목차를 내도 잘라낸다.
"""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID, uuid4

import structlog

from src.clients.llm.base import CompletionRequest, LLMClient, Message
from src.clients.llm.factory import get_llm_client
from src.clients.llm.token_tracker import token_context
from src.core.config import settings
from src.core.section_plan import _countries_or_default, plan_from_config
from src.core.types import SectionPlan
from src.prompts import ReportPreset, load_preset, load_workflow_role

logger = structlog.get_logger(__name__)

DEFAULT_MODEL = settings.planner_model  # 리터럴 재선언 금지 - config가 단일 진실
# 최대 프리셋(예비타당성조사 35섹션)은 direction·key_points 포함 시 매니페스트가
# 7천 토큰을 넘는다 — 4096은 실측 잘림(stop_reason=max_tokens, 2026-08-03)으로 상향.
DEFAULT_MAX_TOKENS = 12000
MAX_SECTIONS = 40  # 무한성 캡 — 초과분은 버리고 경고 (최대 프리셋: 예비타당성조사 35섹션)

# 출력은 제목까지만 — direction·key_points를 LLM에 시키면 35섹션×장문으로
# 출력이 폭주해 잘린다(2026-08-03 실측). 두 필드는 프리셋에서 위치 기반 복사.
_MANIFEST_FORMAT = (
    "마지막 메시지에 아래 형식의 JSON만 출력한다(설명 문장 없이):\n"
    '```json\n{"sections": [{"chapter": 1, "section": 1, "title": "..."}]}\n```\n'
    "규칙: 섹션 제목만 출력한다. direction·key_points·설명은 출력하지 말 것.\n"
    "섹션 수·순서는 프리셋 골격과 동일하게 유지."
)

_SYSTEM = (
    "너는 정부·공공 보고서의 목차 설계자다. "
    "주제와 보고서 종류(JSON)를 받아 장·절 구조의 세부목차를 설계하라.\n"
    "규칙:\n"
    "- 장(chapter)은 3~6개, 각 장의 절(section)은 1~4개로 실무 보고서답게.\n"
    "- 절 제목은 검색 질의로 쓸 수 있게 구체적으로 (예: '고령화 추이와 전망' O, '배경' X).\n"
    "- 마지막 메시지에 아래 형식의 JSON만 출력한다(설명 문장 없이):\n"
    '```json\n{"sections": [{"chapter": 1, "section": 1, "title": "..."}]}\n```'
)


def _parse_manifest(text: str) -> dict[str, Any]:
    """모델 최종 텍스트에서 JSON을 추출. ```json``` 블록 우선, 없으면 마지막 {...}."""
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fenced[-1] if fenced else None
    if candidate is None:
        # fence 없는 응답: 첫 '{'~마지막 '}' — 중첩 객체를 통째로 잡는다.
        start, end = text.find("{"), text.rfind("}")
        candidate = text[start : end + 1] if start != -1 and end > start else None
    if not candidate:
        return {}
    try:
        data = json.loads(candidate)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _to_plan(manifest: dict[str, Any]) -> list[SectionPlan]:
    """매니페스트 → SectionPlan 목록. 형식이 어긋난 항목은 버린다.

    direction·key_points는 프리셋 경로에서만 나오는 부가 정보라 형식이 어긋나면
    항목을 버리지 않고 기본값으로 둔다.
    """
    plan: list[SectionPlan] = []
    for item in manifest.get("sections", []) or []:
        if not isinstance(item, dict):
            continue
        chapter, section, title = item.get("chapter"), item.get("section"), item.get("title")
        if not (isinstance(chapter, int) and chapter >= 1):
            continue
        if not (isinstance(section, int) and section >= 1):
            continue
        if not (isinstance(title, str) and title.strip()):
            continue
        direction = item.get("direction")
        key_points = item.get("key_points")
        plan.append(
            SectionPlan(
                chapter_number=chapter,
                section_number=section,
                title=title.strip(),
                direction=direction.strip() if isinstance(direction, str) else "",
                key_points=[k for k in key_points if isinstance(k, str)]
                if isinstance(key_points, list)
                else [],
            )
        )
    return plan


def _volume_field(sec: dict[str, Any], key: str) -> int | None:
    """목차 절의 분량 지정(자) — 절 바로 아래나 volume_target 안 어느 쪽이든 받는다.

    시사점·제언처럼 짧아야 하는 절을 위해 절 단위로 상한을 건다(2026-08-24 지시).
    값이 깨졌으면 조용히 무시한다 — 분량은 품질 조절이지 계약이 아니라서, 여기서
    실행을 멈추면 목차 한 글자 때문에 런이 죽는다.
    """
    raw = sec.get(key)
    if raw is None and isinstance(sec.get("volume_target"), dict):
        raw = sec["volume_target"].get(key)
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _outline_section_id(sec: dict[str, Any], seen: set[UUID]) -> UUID:
    """outline 항목의 안정 id 채택. 없거나 깨졌거나 중복이면 새로 발급(PK 충돌 방지).

    이 채택이 절 정체성의 전부다: outline id가 곧 SectionPlan.section_id →
    sections.id → 리허설 캐시 키라서, 목차를 다시 plan으로 내려도 같은 절은
    같은 id를 유지한다(2026-08-21 절 정체성 수술).
    """
    try:
        sid = UUID(str(sec.get("id")))
    except (ValueError, TypeError, AttributeError):
        sid = uuid4()
    if sid in seen:
        sid = uuid4()
    seen.add(sid)
    return sid


def plan_from_outline(outline: dict[str, Any]) -> list[SectionPlan]:
    """사용자 확정 목차(config.outline) → SectionPlan. LLM 호출 없는 결정적 경로.

    생성 화면에서 프리셋 골격을 펼쳐 편집·확정한 목차다 — 사용자가 본 것과 실행
    결과가 정확히 일치해야 하므로 LLM을 태우지 않는다. 장·절 번호는 배열 위치
    (1-base)에서 파생한다 — 편집·재정렬과 번호가 어긋날 수 없다. section_id는
    outline 항목의 안정 id를 채택한다 — 재플래닝이 정체성을 리셋하지 않는다.
    builds_on의 id 토큰("s:<uuid>")은 **현재** 번호 라벨("4.1")로 되돌려 싣는다 —
    하류(core/builds_on·ledger)는 종전 라벨 계약 그대로다. 제목 없는 절은
    버리고, 유효 섹션이 없으면 ValueError(빈 목차로 후속 단계를 돌리지 않는다).
    """
    from src.core.outline import position_maps, token_to_label

    chapters = outline.get("chapters") if isinstance(outline, dict) else None
    # 1차 통과: id→현재 위치 지도(builds_on 토큰 해석은 앞뒤 어느 절이든 가리킨다).
    label_by_sec, num_by_ch, _, _ = position_maps(outline if isinstance(outline, dict) else {})
    plan: list[SectionPlan] = []
    seen_ids: set[UUID] = set()
    for ci, chapter in enumerate(chapters or [], start=1):
        if not isinstance(chapter, dict):
            continue
        # 장 제목은 검색 질의·작성 프롬프트의 맥락이라 절마다 실어 보낸다 — 여태
        # config.outline에만 있어서 위치로 되찾아야 했고(stages._chapter_groups),
        # 정작 검색·작성에는 한 번도 안 닿았다.
        ch_title = chapter.get("title")
        ch_title = ch_title.strip() if isinstance(ch_title, str) else ""
        sections = chapter.get("sections")
        for si, sec in enumerate(sections if isinstance(sections, list) else [], start=1):
            if not isinstance(sec, dict):
                continue
            title = sec.get("title")
            if not (isinstance(title, str) and title.strip()):
                continue
            direction = sec.get("direction")
            key_points = sec.get("key_points")
            analysts = sec.get("analysts")
            builds_on_raw = sec.get("builds_on")
            builds_on: list[str] = []
            for b in builds_on_raw if isinstance(builds_on_raw, list) else []:
                if not isinstance(b, str):
                    continue
                label = token_to_label(b, label_by_sec, num_by_ch)
                if label is None:
                    # 대상 절이 삭제된 토큰 — 의존만 걷어내고 실행은 계속(절 격리).
                    logger.warning("planner.builds_on_unresolved", ref=b, section=f"{ci}.{si}")
                    continue
                builds_on.append(label)
            plan.append(
                SectionPlan(
                    section_id=_outline_section_id(sec, seen_ids),
                    chapter_number=ci,
                    section_number=si,
                    title=title.strip(),
                    chapter_title=ch_title,
                    direction=direction.strip() if isinstance(direction, str) else "",
                    key_points=[k for k in key_points if isinstance(k, str)]
                    if isinstance(key_points, list)
                    else [],
                    analysts=[a for a in analysts if isinstance(a, str)]
                    if isinstance(analysts, list)
                    else [],
                    builds_on=builds_on,
                    # 특허 검색어 — 목차 화면에서 사람이 적는다(특허분석 절만 해당).
                    patent_keyword=(
                        kw.strip() if isinstance(kw := sec.get("patent_keyword"), str) else ""
                    ),
                    # 해외 관청 — 키 없음은 기본 4개국, 빈 목록은 '해외 안 함'
                    # (section_plan.load_section_plan과 같은 규칙).
                    patent_countries=_countries_or_default(sec.get("patent_countries")),
                    min_chars=_volume_field(sec, "min_chars"),
                    max_chars=_volume_field(sec, "max_chars"),
                )
            )
    if not plan:
        raise ValueError("outline에 유효한 섹션이 없습니다")
    if len(plan) > MAX_SECTIONS:
        logger.warning("planner.outline_truncated", planned=len(plan), cap=MAX_SECTIONS)
        plan = plan[:MAX_SECTIONS]
    return plan


def merge_section_plan(old_plan: list[SectionPlan], outline: dict[str, Any]) -> list[SectionPlan]:
    """목차 변경 후 plan 재생성 — 같은 id의 절은 브리프 산출(search_queries)을 승계.

    plan의 다른 필드(방향·핵심 포인트·에이전트·builds_on·번호)는 전부 outline에서
    파생되므로 재생성이 곧 최신화다. search_queries만 브리프 단계 산출이라 여기서
    잇는다 — 버리면 목차 옆 절 하나 고쳤다고 전 절이 제목 검색으로 강등된다.
    """
    new_plan = plan_from_outline(outline)
    old_by_id = {p.section_id: p for p in old_plan}
    merged: list[SectionPlan] = []
    for p in new_plan:
        prev = old_by_id.get(p.section_id)
        if prev is not None and not p.search_queries and prev.search_queries:
            p = p.model_copy(update={"search_queries": list(prev.search_queries)})
        merged.append(p)
    return merged


def plan_is_stale(config: dict[str, Any] | None) -> bool:
    """정본(_section_plan)이 목차와 어긋났는가 — 절 집합·제목·방향·핵심 포인트·담당 기준."""
    stored = plan_from_config(config)
    fresh = effective_plan(config)
    if len(stored) != len(fresh):
        return True
    keys = ("section_id", "chapter_number", "section_number", "title", "direction", "key_points")
    for a, b in zip(stored, fresh, strict=True):
        if any(getattr(a, k) != getattr(b, k) for k in keys) or list(a.analysts) != list(
            b.analysts
        ):
            return True
    return False


def effective_plan(config: dict[str, Any] | None) -> list[SectionPlan]:
    """**지금 목차**에서 파생한 계획 — 정본(_section_plan)이 목차와 어긋나면 목차가 이긴다.

    정본은 설계 브리프 시점의 계약이지만, 목차 저장 뒤의 재계산이 저장 커밋 전의 옛
    계획을 읽어 되쓰는 경쟁 조건 때문에 **옛 제목·옛 담당으로 굳은 정본**이 실존했다
    (2026-09-15 운영: 8절 목차에 4절짜리 8/12 계획 — 재작성이 옛 계약으로 쓰고, 새 절은
    미반영 목록에 아예 안 떴다). 정본이 없는 옛 보고서(5건)도 같은 함정이다.

    수집·작성이 끝난 뒤의 경로(미반영 판정·절 재작성·설계 재계산)는 전부 이것을 쓴다 —
    사람이 마지막으로 저장한 목차가 곧 계약이다. 브리프가 붙인 검색 질의만 정본에서 잇는다.
    """
    stored = plan_from_config(config)
    outline = (config or {}).get("outline") if isinstance(config, dict) else None
    if not isinstance(outline, dict) or not outline.get("chapters"):
        return stored
    try:
        return merge_section_plan(stored, outline)
    except ValueError:
        return stored


def _resolve_preset(report_type: str) -> ReportPreset | None:
    """report_type이 프리셋 카탈로그 키면 프리셋, 아니면 None(자유 목차 경로)."""
    try:
        return load_preset(report_type)
    except KeyError:
        return None


def _preset_skeleton(preset: ReportPreset) -> dict[str, Any]:
    """LLM에 줄 프리셋 골격 — 에이전트 배정은 코드가 하므로 agents는 제외한다."""
    return {
        "name": preset.name,
        "domain_context": preset.domain_context,
        "chapters": [
            {
                "title": ch.title,
                "sections": [
                    {"title": s.title, "direction": s.direction, "key_points": s.key_points}
                    for s in ch.sections
                ],
            }
            for ch in preset.chapters
        ],
    }


def _enrich_from_preset(plan: list[SectionPlan], preset: ReportPreset) -> list[SectionPlan]:
    """생성 목차의 섹션을 프리셋 섹션에 위치로 대응시켜 에이전트·방향·핵심포인트를 채운다.

    toc_system 규칙상 챕터 수·순서는 프리셋과 동일하게 유지되므로 챕터는 번호로,
    챕터 안의 섹션은 등장 순서(초과분은 마지막 섹션)로 매핑한다 — LLM 판단이 아닌
    결정적 배정. LLM에는 제목만 시키므로 direction·key_points도 여기서 프리셋
    원문을 복사한다(출력 폭주 방지 + 카탈로그가 단일 진실). 프리셋 범위 밖
    챕터는 그대로 둔다.
    """
    counters: dict[int, int] = {}
    enriched: list[SectionPlan] = []
    for sp in plan:
        idx = counters.get(sp.chapter_number, 0)
        counters[sp.chapter_number] = idx + 1
        if 1 <= sp.chapter_number <= len(preset.chapters):
            sections = preset.chapters[sp.chapter_number - 1].sections
            src = sections[min(idx, len(sections) - 1)]
            sp = sp.model_copy(
                update={
                    "analysts": list(src.agents),
                    "direction": sp.direction or src.direction,
                    "key_points": sp.key_points or list(src.key_points),
                }
            )
        enriched.append(sp)
    return enriched


async def plan_sections(
    topic: str,
    report_type: str,
    *,
    model: str = DEFAULT_MODEL,
    client: LLMClient | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    user_id: UUID | None = None,
    project_id: UUID | None = None,
) -> list[SectionPlan]:
    """주제·보고서 종류로 목차를 설계해 SectionPlan 목록으로 반환한다.

    report_type이 프리셋 카탈로그 키면 toc_system+프리셋 골격으로 설계하고
    섹션별 담당 분석 에이전트를 배정한다. 유효한 섹션이 하나도 없으면
    ValueError — 빈 목차로 후속 단계(수집·작성)를 돌리는 것보다 실패가 낫다.
    """
    client = client or get_llm_client()
    preset = _resolve_preset(report_type)
    if preset is not None:
        system = f"{load_workflow_role('toc_system')}\n\n{_MANIFEST_FORMAT}"
        user = json.dumps({"topic": topic, "preset": _preset_skeleton(preset)}, ensure_ascii=False)
    else:
        system = _SYSTEM
        user = json.dumps({"topic": topic, "report_type": report_type}, ensure_ascii=False)
    # 1회 재시도: 출력 잘림(max_tokens) 등으로 파싱이 깨질 수 있고, LOCAL
    # 카세트는 실패 응답도 녹화·재생하므로 같은 입력의 재시도는 오염된 녹화를
    # 그대로 돌려받는다 — 재시도에는 별도 cache_key를 부여해 우회한다.
    plan: list[SectionPlan] = []
    for attempt in (0, 1):
        request = CompletionRequest(
            model=model,
            system=system,
            messages=[Message(role="user", content=user)],
            max_tokens=max_tokens,
            cache_key=f"plan-retry:{report_type}:{topic}" if attempt else None,
        )
        with token_context(user_id=user_id, project_id=project_id, operation="plan.outline"):
            response = await client.complete(request)
        plan = _to_plan(_parse_manifest(response.content))
        if plan:
            break
        logger.warning(
            "planner.parse_failed",
            topic=topic,
            attempt=attempt,
            stop_reason=response.stop_reason,
            output_tokens=response.output_tokens,
        )
    if not plan:
        raise ValueError(f"플래너가 유효한 목차를 반환하지 않음 (topic={topic!r})")
    if len(plan) > MAX_SECTIONS:
        logger.warning("planner.truncated", planned=len(plan), cap=MAX_SECTIONS)
        plan = plan[:MAX_SECTIONS]
    if preset is not None:
        plan = _enrich_from_preset(plan, preset)
    logger.info("planner.done", topic=topic, n_sections=len(plan), preset=preset and preset.name)
    return plan
