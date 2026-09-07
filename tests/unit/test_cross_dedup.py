"""절 간 중복 소거 — 뒤 절의 복사 문장만 줄 단위로 걷는다(2026-09-06 철강 4장 실측의 처방)."""

from __future__ import annotations

from src.services.sections.cross_dedup import dedup_across_sections

DUP = (
    "ㅇ CBAM 시행 초기인 2026년경 한국 판재류의 대EU 수출 감소율은 약 2.9%로 추정되며, "
    "2030년에는 2022년 대비 10.4% 감소할 것으로 전망됨(출처 29)"
)
FIRST = "□ 통상 압박\n\n" + DUP + "\n\nㅇ 다른 문장 하나가 여기 있음(출처 3)\n"
LATER = (
    "□ 내역① 배경\n\n"
    "ㅇ 전환기 감축수단이 필요함(출처 17)\n\n"
    + DUP
    + "\n\nㅇ 내역①만의 고유한 서술로 이 절의 몫을 전개함(출처 12)\n"
)
COPIES = [
    "ㅇ 국내 조강생산은 2025년 6,220만 톤으로 전년 대비 2.2% 감소하였으며 세계 6위 수준임(출처 16)",
    "ㅇ 국내 철강 CBAM 인증서 부담은 2026년 851억 원에서 2034년 5,589억 원으로 확대됨(출처 16)",
    "ㅇ 2035 NDC는 2018년 대비 53~61% 감축으로 확정되었고 산업부문은 24.3% 감축 경로임(출처 4)",
    "ㅇ 글로벌 공급과잉 규모가 2021년 4.7억 톤에서 2024년 5.9억 톤으로 확대됨(출처 12)",
]


class TestDedup:
    def test_later_copy_is_removed_and_first_kept(self):
        r = dedup_across_sections([("1.1", FIRST), ("1.5", LATER)])
        assert DUP in r.contents["1.1"]
        assert DUP not in r.contents["1.5"]
        assert len(r.removed["1.5"]) == 1
        assert "내역①만의 고유한 서술" in r.contents["1.5"]

    def test_parent_with_children_is_not_removed(self):
        later = "□ 배경\n\n" + DUP + "\n- 하위 불릿이 이 문장을 받는다(출처 1)\n"
        r = dedup_across_sections([("1.1", FIRST), ("1.5", later)])
        assert DUP in r.contents["1.5"]
        assert r.skipped.get("1.5", 0) >= 1

    def test_budget_caps_removals(self):
        first = "□ 앞\n\n" + "\n\n".join(COPIES) + "\n"
        later = "□ 뒤\n\n" + "\n\n".join(COPIES) + "\n"
        r = dedup_across_sections([("1.1", first), ("1.2", later)])
        # 4문장 × 15% = 0 → 최소 예산 2건까지만 걷는다
        assert len(r.removed.get("1.2", [])) == 2
        assert r.skipped.get("1.2", 0) == 2

    def test_no_duplicates_no_change(self):
        a = "ㅇ 국내 조강생산은 2025년 6,220만 톤으로 전년 대비 2.2% 감소함(출처 16)\n"
        b = "ㅇ 포스코는 2027년 시운전을 목표로 연산 30만 톤급 HyREX 실증설비를 착공함(출처 31)\n"
        r = dedup_across_sections([("1.1", a), ("1.2", b)])
        assert r.n_removed == 0 and r.contents["1.2"] == b
