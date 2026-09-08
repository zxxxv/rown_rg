"""절 API의 결정층 처리 내역(processing) — 지운 것은 실물까지, 옛 절은 빈 값(2026-09-08).

누적 문맥·절 간 소거·메모 소거·표 참조화·교정층은 본문을 말없이 바꾼다. 화면이 그 사실을
못 보면 결정층이 조용히 틀려도 사람이 못 잡는다(조용한 삭제 금지 계약).
"""

from __future__ import annotations

from types import SimpleNamespace

from src.api.routers.projects import _processing_info


def _row(meta: dict | None) -> SimpleNamespace:
    return SimpleNamespace(meta=meta)


class TestProcessingInfo:
    def test_old_section_without_meta_is_empty(self) -> None:
        p = _processing_info(_row(None))
        assert p.cumulative is False and p.stacked is None
        assert p.memo_scrubbed == [] and p.citation_repairs == 0

    def test_cumulative_section_carries_stack_and_folded(self) -> None:
        p = _processing_info(_row({"cumulative_stacked": 7, "cumulative_folded": ["1.1", "1.2"]}))
        assert p.cumulative is True and p.stacked == 7
        assert p.folded == ["1.1", "1.2"]

    def test_zero_stack_is_still_cumulative(self) -> None:
        # 첫 절은 앞 절이 없어 0개를 받지만 누적 모드로 쓴 절이다.
        p = _processing_info(_row({"cumulative_stacked": 0}))
        assert p.cumulative is True and p.stacked == 0

    def test_removed_texts_are_exposed_verbatim(self) -> None:
        meta = {
            "memo_scrubbed": ["(출처 3 미해당 - 앞 절 값)"],
            "cross_dedup_removed": ["ㅇ 겹친 문장", ""],
            "antecedent_restored": ["ㅇ 이 두 지표는"],
            "table_dedup_removed": ["3.2 ← 2.2 수요 전망표"],
            "conjunctions_tidied": 2,
            "part_artifacts_scrubbed": 5,
        }
        p = _processing_info(_row(meta))
        assert p.memo_scrubbed == ["(출처 3 미해당 - 앞 절 값)"]
        assert p.cross_dedup_removed == ["ㅇ 겹친 문장"]
        assert p.antecedent_restored == ["ㅇ 이 두 지표는"]
        assert p.table_dedup_removed == ["3.2 ← 2.2 수요 전망표"]
        assert p.conjunctions_tidied == 2 and p.part_artifacts_scrubbed == 5

    def test_legacy_int_count_for_cross_dedup_is_ignored(self) -> None:
        # 옛 런은 cross_dedup_removed에 건수(int)를 실었다 - 실물이 없으니 빈 목록.
        p = _processing_info(_row({"cross_dedup_removed": 4}))
        assert p.cross_dedup_removed == []

    def test_citation_repairs_count_only_content_changes(self) -> None:
        repair = {"removed": ["(출처 9)"], "fixed": ["3→5", "2→7"], "held": ["(출처 1)"]}
        p = _processing_info(_row({"citation_repair": repair}))
        assert p.citation_repairs == 3
