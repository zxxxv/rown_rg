"""SectionPlan 직렬화 — ``projects.config["_section_plan"]`` 정본.

plan은 오래 "projects 테이블에 자리가 없다"는 이유로 게이트 payload에만 실렸다. 그
결과 목차 표현이 세 벌로 갈라져 서로 다른 것을 알게 됐다:

======================  ==========  ==================================  =============
표현                    section_id  direction / key_points / analysts   chapter_title
======================  ==========  ==================================  =============
``config.outline``      없음        있음                                장 레벨에 있음
게이트 payload          있음        있음                                없음
``sections`` 행         있음        없음                                있음
======================  ==========  ==================================  =============

새는 지점이 이미 있었다(2026-08-14 운영 DB 실측). ``sections.chapter_title``을
``services/sections/store.py``가 ``load_preset()``에서 가져오는 바람에:

- 프리셋 없는 프로젝트(탄소규제 런)는 전부 ``'1장'~'4장'``으로 저장됐다 —
  ``config.outline``에는 ``'글로벌 RE100'·'EU CBAM'…``이 멀쩡히 있는데도.
- 프리셋을 쓰되 장을 더한 프로젝트는 6장에 프리셋 6번째 제목이 붙어 **틀린 제목**이
  저장됐다(폴백보다 나쁘다 — 그럴듯해서 안 보인다).

config는 제약 없는 JSONB라 자리는 처음부터 있었다. plan을 여기 정본으로 두면 게이트
payload 왕복·``_rehydrate_section_plan``·위치 대응 복원이 전부 파생으로 내려간다.

주의: JSONB를 in-place로 고치면 SQLAlchemy가 dirty로 표시하지 않아 커밋해도 안 써진다.
그래서 :func:`config_with_plan`은 **항상 새 dict를 돌려준다** — 호출부가 실수할 수 없게
API 모양으로 못 박은 것이다(선례: ``workflows/runner.py``의 ``models`` 스냅샷 재할당).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from src.core.types import DEFAULT_PATENT_COUNTRIES, SectionPlan, normalize_patent_countries

# config 안의 내부 키. 밑줄 접두는 "서버 소유, 사용자 옵션 아님" 표시다.
SECTION_PLAN_KEY = "_section_plan"


def _countries_or_default(value: Any) -> list[str]:
    """해외 관청 목록 — 키가 없으면(구버전 계획) 기본 4개국, 있으면 그대로(빈 것 포함)."""
    normalized = normalize_patent_countries(value)
    return list(DEFAULT_PATENT_COUNTRIES) if normalized is None else normalized


def _optional_int(value: Any) -> int | None:
    """숫자면 int, 아니면 None — 깨진 값이 절 하나를 통째로 못 쓰게 만들지 않는다."""
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def dump_section_plan(plan: Sequence[SectionPlan]) -> list[dict[str, Any]]:
    """SectionPlan 목록 → JSON 직렬화 가능한 dict 목록."""
    return [
        {
            "section_id": str(s.section_id),
            "chapter_number": s.chapter_number,
            "section_number": s.section_number,
            "title": s.title,
            "chapter_title": s.chapter_title,
            "direction": s.direction,
            "key_points": list(s.key_points),
            "analysts": list(s.analysts),
            "search_queries": list(s.search_queries),
            "builds_on": list(s.builds_on),
            "patent_keyword": s.patent_keyword,
            "patent_countries": list(s.patent_countries),
            # min/max_chars가 여기 없어 절별 분량 상한이 왕복에서 소실됐다
            # (2026-09-06 발견). 필드를 하나씩 열거하는 구조라 모델에 필드를 더해도
            # 조용히 버려진다 — 새 필드를 추가하면 여기와 load_section_plan 양쪽을
            # 반드시 같이 고칠 것.
            "min_chars": s.min_chars,
            "max_chars": s.max_chars,
        }
        for s in plan
    ]


def load_section_plan(items: Any) -> list[SectionPlan]:
    """dict 목록 → SectionPlan 목록. 깨진 항목은 건너뛴다(복원이 실행을 죽이면 안 된다).

    구버전 payload에는 chapter_title이 없다 — .get 기본값으로 읽어 빈 문자열이 되고,
    그러면 검색·작성이 장 맥락 없이 돌던 옛 동작과 같아진다(조용한 열화, 크래시 아님).
    """
    plan: list[SectionPlan] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            plan.append(
                SectionPlan(
                    section_id=UUID(str(item["section_id"])),
                    chapter_number=int(item["chapter_number"]),
                    section_number=int(item["section_number"]),
                    title=str(item["title"]),
                    chapter_title=str(item.get("chapter_title") or ""),
                    direction=str(item.get("direction") or ""),
                    key_points=[str(k) for k in (item.get("key_points") or [])],
                    analysts=[str(a) for a in (item.get("analysts") or [])],
                    search_queries=[str(q) for q in (item.get("search_queries") or [])],
                    builds_on=[str(b) for b in (item.get("builds_on") or [])],
                    patent_keyword=str(item.get("patent_keyword") or ""),
                    # 키 없음(이 필드 이전 계획)은 기본 4개국, 빈 목록은 '해외 안 함'.
                    patent_countries=_countries_or_default(item.get("patent_countries")),
                    min_chars=_optional_int(item.get("min_chars")),
                    max_chars=_optional_int(item.get("max_chars")),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return plan


def plan_from_config(config: dict[str, Any] | None) -> list[SectionPlan]:
    """projects.config에 저장된 정본 plan. 없으면 빈 목록."""
    if not isinstance(config, dict):
        return []
    return load_section_plan(config.get(SECTION_PLAN_KEY))


def config_with_plan(config: dict[str, Any] | None, plan: Sequence[SectionPlan]) -> dict[str, Any]:
    """plan을 담은 **새** config dict. plan이 비면 키를 지운다(정본 없음 = 없음).

    반드시 반환값을 재할당할 것 — ``project.config = config_with_plan(...)``.
    in-place 수정은 SQLAlchemy가 감지하지 못한다(모듈 docstring 참조).
    """
    updated = dict(config or {})
    if plan:
        updated[SECTION_PLAN_KEY] = dump_section_plan(plan)
    else:
        updated.pop(SECTION_PLAN_KEY, None)
    return updated
