"""소형 수리 3종(2026-09-08 E3 정독 처방) — 접속사 정리·선행사 보호·표 재게재 소거."""

from __future__ import annotations

from src.services.generation.cumulative import tidy_conjunctions
from src.services.sections.antecedent import restore_antecedents
from src.services.sections.table_dedup import dedup_tables_across


class TestTidyConjunctions:
    def test_double_conjunction_and_cell_lead(self):
        text = "- 이외에도 또한 보에스타핀의 다출원이 확인됨\n| 이외에도 테노바, 잘츠기터 | 5 |"
        out, n = tidy_conjunctions(text)
        assert n == 2
        assert "이외에도 또한" not in out and "| 테노바" in out
        assert out.startswith("- 또한 보에스타핀")

    def test_single_conjunction_untouched(self):
        text = "또한 국내 특수강사는 인증을 확보함"
        assert tidy_conjunctions(text) == (text, 0)


class TestRestoreAntecedents:
    def test_restores_definition_before_demonstrative(self):
        original = "ㅇ 후보 1-4와 1-5가 채택 대상임\nㅇ 두 후보는 각각 4.594점과 4.375점임"
        deduped = "ㅇ 두 후보는 각각 4.594점과 4.375점임"
        out, restored = restore_antecedents(original, deduped, ["후보 1-4와 1-5가 채택 대상임"])
        assert out == original
        assert restored == ["후보 1-4와 1-5가 채택 대상임"]

    def test_no_demonstrative_no_restore(self):
        original = "ㅇ 정의 문장\nㅇ 시장은 성장함"
        deduped = "ㅇ 시장은 성장함"
        out, restored = restore_antecedents(original, deduped, ["정의 문장"])
        assert out == deduped and restored == []


class TestTableDedup:
    TABLE = (
        "표: 가용예산 추정\n| 항목 | 규모 |\n|------|------|\n"
        "| 국비 | 1,000 |\n| 지방비 | 200 |\n| 민간 | 300 |"
    )

    def test_repeated_table_replaced_by_reference(self):
        labeled = [("1.2", "서두\n" + self.TABLE + "\n말미"), ("4.3", "재원 논거\n" + self.TABLE)]
        new, removed = dedup_tables_across(labeled)
        assert "4.3" in new and "1.2" not in new
        assert "(표는 1.2절 참조 — 가용예산 추정)" in new["4.3"]
        assert "| 국비 | 1,000 |" not in new["4.3"]
        assert removed["4.3"] == ["(표는 1.2절 참조 — 가용예산 추정)"]

    def test_different_table_kept(self):
        other = "표: 다른 표\n| 항목 | 규모 |\n|------|------|\n| A | 1 |\n| B | 2 |\n| C | 3 |"
        new, removed = dedup_tables_across([("1.2", self.TABLE), ("4.3", other)])
        assert new == {} and removed == {}

    def test_chart_fence_untouched(self):
        fenced = "```chart\ntable: |\n" + self.TABLE + "\n```"
        new, _ = dedup_tables_across([("1.2", self.TABLE), ("4.3", fenced)])
        assert new == {}


class TestScrubPartArtifacts:
    def test_heading_and_ghost_refs(self):
        from src.services.sections.part_refs import scrub_part_artifacts

        text = (
            "### 저탄소 공정 기술 격차표 (1)\n"
            "- 인식상 평가(3.3.2 참조)와 정합적임(출처 14)\n"
            "□ 이 절은 3.3.2~3.3.7에서 확정한 격차 항목을 유형화함\n"
            "ㅇ 원자력 등급 대응(3.3.6절 참조)"
        )
        out, n = scrub_part_artifacts(text)
        assert n == 4
        assert out.startswith("□ 저탄소 공정 기술 격차표 (1)")
        assert "(앞 파트 참조)" in out and "앞 파트에서 확정한" in out
        assert "3.3." not in out

    def test_plain_text_untouched(self):
        from src.services.sections.part_refs import scrub_part_artifacts

        text = "ㅇ 2.2절 참조 및 버전 3.1.4 기반 소프트웨어"
        out, n = scrub_part_artifacts(text)
        assert n == 0 and out == text
