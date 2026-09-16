"""필수 산출물의 배정·검출·보강 — 계약(prompts.outputs)을 세 단계가 같은 자로 읽게 한다.

- outputs_for_section: 절에 배정된 에이전트(개인 카탈로그 포함)의 필수 산출물 합집합.
- missing_outputs: 본문의 **구조 줄**(소제목·표 제목·굵은 머리·표 머리행)에서 키워드를
  찾아 없는 산출물을 돌려준다. 본문 산문에 "TOWS"가 언급된 것은 산출물이 아니다.
- ensure_titles_cover: 파트 계획이 산출물마다 소주제 하나를 갖게 빠진 것을 뒤에 붙인다.
- outputs_note: 보강 재생성에 얹는 지시 한 줄.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from src.core.types import SectionPlan
from src.prompts import AnalystSpec
from src.prompts.outputs import RequiredOutput

_STRUCTURE_LINE_RE = re.compile(r"^\s*(?:#{1,6}\s|□|ㅇ|○|◦|■|▶|표\s*[:：]|그림\s*[:：]|\*\*|\|)")


def outputs_for_section(
    section: SectionPlan, catalog: Mapping[str, AnalystSpec] | None
) -> list[RequiredOutput]:
    """배정 에이전트의 필수 산출물 — 여러 에이전트면 이름으로 합친다(요구 아닌 것은 뺀다)."""
    from src.services.generation.writer_context import _resolve

    out: list[RequiredOutput] = []
    seen: set[str] = set()
    for name in section.analysts:
        spec = _resolve(name, dict(catalog) if catalog is not None else None)
        if spec is None:
            continue
        for o in spec.required_outputs:
            if o.required and o.name not in seen:
                seen.add(o.name)
                out.append(o)
    return out


def _structure_text(content: str) -> str:
    lines = [ln for ln in (content or "").split("\n") if _STRUCTURE_LINE_RE.match(ln)]
    return "\n".join(lines).lower()


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def output_present(content_structure: str, output: RequiredOutput) -> bool:
    haystack = re.sub(r"\s+", " ", content_structure)
    for kw in output.keywords:
        k = _norm(kw)
        if k and k in haystack:
            return True
    return False


def missing_outputs(content: str, outputs: Sequence[RequiredOutput]) -> list[RequiredOutput]:
    """구조 줄에 키워드가 하나도 없는 필수 산출물(계약 순서 유지)."""
    if not content or not outputs:
        return []
    structure = _structure_text(content)
    return [o for o in outputs if o.required and not output_present(structure, o)]


def ensure_titles_cover(titles: Sequence[str], outputs: Sequence[RequiredOutput]) -> list[str]:
    """파트 소주제가 산출물을 하나도 안 맡으면 그 산출물 이름을 소주제로 덧붙인다.

    파트 계획은 "구성안 밖 소주제 금지"로 구성안을 따르는데, 구성안이 산출물을 빠뜨리면
    그 산출물은 파트가 없어 영영 안 쓰인다(2026-09-16: SWOT 절의 TOWS·이슈·소결).
    """
    out = [t for t in titles if t.strip()]
    joined = _norm(" | ".join(out))
    for o in outputs:
        if not o.required:
            continue
        if any(_norm(k) and _norm(k) in joined for k in o.keywords):
            continue
        title = o.name[:40]
        if title not in out:
            out.append(title)
            joined = _norm(" | ".join(out))
    return out


def outputs_note(missing: Sequence[RequiredOutput]) -> str:
    """보강 재생성 지시 — 무엇을 어떤 형태로 넣어야 하는지까지 말한다."""
    kind_ko = {"table": "표", "chart": "표 또는 구조도", "heading": "소제목 블록", "text": "문단"}
    items = " / ".join(f"{o.name} ({kind_ko.get(o.kind, '문단')})" for o in missing)
    return (
        "다음 필수 산출물이 본문에 없다 — 각각을 그 형태로 반드시 포함하고, 소제목이나"
        f" 표 제목에 그 이름이 드러나게 하라: {items}"
    )


def outputs_plan_line(outputs: Sequence[RequiredOutput]) -> str:
    """파트 계획·브리프에 싣는 한 줄 — 이름만(형태는 작성기가 정한다)."""
    names = [o.name for o in outputs if o.required]
    return " / ".join(names)
