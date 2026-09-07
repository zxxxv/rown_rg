"""절 간 중복 소거 — 앞 절에 이미 있는 문장을 뒤 절에서 결정적으로 걷는다.

qa/cross_section.duplicate_pairs가 잡는 "거의 그대로 복사된 문장"(글자 2-gram 겹침 ≥ 0.80)은
병렬 작성의 구조적 산물이다: 절마다 자기 근거만 보므로 같은 자료가 여러 절 상위에
걸리면 같은 문장이 여러 절에 실린다. 2026-09-06 철강 4장 실측: 재작성 뒤에도 1.5~1.8
내역사업 절이 1.1·1.2 문장을 9~13건씩 재서술해 critical 4건이 남았다. 검출은 있었고
지우는 코드가 없었다.

원칙:
- **뒤 절에서 걷는다.** 앞 절이 정본이다(문서 순서 = 서술 순서, builds_on도 앞→뒤).
- **줄 단위로만 걷는다.** citation_repair._remove_unit_line의 가드를 그대로 쓴다 —
  문장이 줄의 일부이거나, 지우면 하위 불릿이 고아가 되거나, 다음 줄이 지시어로
  시작하면 포기한다. 열거(라벨: A, B, C)도 걷지 않는다.
- **예산.** 절당 문장 수의 15%까지만 — 그 이상 겹치면 절 자체를 다시 써야 한다.
- 표·헤딩·차트 펜스는 claim_units가 애초에 단위로 안 만든다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.services.qa.cross_section import DUPLICATE_THRESHOLD, duplicate_pairs
from src.services.qa.gate import claim_units
from src.services.sections.citation_repair import _is_enumeration, _remove_unit_line

REMOVAL_BUDGET_RATIO = 0.15
MIN_BUDGET = 2


@dataclass
class CrossDedupResult:
    contents: dict[str, str]  # 절 라벨 → 소거 후 본문
    removed: dict[str, list[str]] = field(default_factory=dict)  # 절 라벨 → 걷어낸 문장
    skipped: dict[str, int] = field(default_factory=dict)  # 절 라벨 → 가드에 막힌 수

    @property
    def n_removed(self) -> int:
        return sum(len(v) for v in self.removed.values())


def dedup_across_sections(
    sections: list[tuple[str, str]],
    *,
    threshold: float = DUPLICATE_THRESHOLD,
    budget_ratio: float = REMOVAL_BUDGET_RATIO,
) -> CrossDedupResult:
    """[(절 라벨, 본문)] (목차 순서) → 뒤 절의 복사 문장을 걷은 결과."""
    contents = {ref: content for ref, content in sections}
    budgets = {
        ref: max(MIN_BUDGET, int(len(claim_units(content or "")) * budget_ratio))
        for ref, content in sections
    }
    removed: dict[str, list[str]] = {}
    skipped: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    for pair in duplicate_pairs(sections, threshold=threshold):
        ref, unit = pair.second_ref, pair.second_text
        key = (ref, unit)
        if key in seen:
            continue
        seen.add(key)
        if len(removed.get(ref, [])) >= budgets.get(ref, MIN_BUDGET):
            skipped[ref] = skipped.get(ref, 0) + 1
            continue
        if _is_enumeration(unit):
            skipped[ref] = skipped.get(ref, 0) + 1
            continue
        new = _remove_unit_line(contents[ref], unit)
        if new is None:
            skipped[ref] = skipped.get(ref, 0) + 1
            continue
        contents[ref] = new
        removed.setdefault(ref, []).append(unit)
    return CrossDedupResult(contents=contents, removed=removed, skipped=skipped)
