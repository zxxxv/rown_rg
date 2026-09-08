"""자료 등급의 랭킹 반영 — 감점 가중치와 출처 상한 차등 단위 테스트.

계약: 등급은 **동점 처리 수준의 감점**이지 관련성을 뒤집는 권한이 아니다.
등급이 없는 자료(업로드·라이브러리)는 반드시 중립이어야 한다.
"""

from uuid import uuid4

from src.services.retrieval._reranking import _cap_per_source, reliability_weight
from src.services.retrieval.base import SearchHit


def _hit(score: float, *, reliability: str | None = None, source_id=None) -> SearchHit:
    meta = {"reliability": reliability} if reliability is not None else {}
    return SearchHit(
        chunk_id=uuid4(),
        content="본문",
        source_id=source_id or uuid4(),
        chunk_index=0,
        metadata=meta,
        score=score,
        score_source="reranker",
    )


class TestReliabilityWeight:
    def test_high_is_neutral(self):
        assert reliability_weight(_hit(0.9, reliability="high")) == 1.0

    def test_unlabeled_source_is_neutral(self):
        """업로드·라이브러리 자료는 등급이 없다 — 감점하면 사용자 파일이 밀린다."""
        assert reliability_weight(_hit(0.9)) == 1.0
        assert reliability_weight(_hit(0.9, reliability=None)) == 1.0

    def test_low_is_penalized_most(self):
        high = reliability_weight(_hit(0.9, reliability="high"))
        medium = reliability_weight(_hit(0.9, reliability="medium"))
        low = reliability_weight(_hit(0.9, reliability="low"))
        assert low < medium < high

    def test_penalty_cannot_flip_a_clear_relevance_gap(self):
        """0.9 low가 0.5 high를 이겨야 한다 — 등급은 동점 처리용이다."""
        assert 0.9 * reliability_weight(_hit(0.9, reliability="low")) > 0.5


class TestLowReliabilitySourceCap:
    def test_low_source_gets_half_the_normal_slots(self):
        """자료가 넉넉할 때 low 출처의 절당 상한이 절반으로 조여진다.

        기본 설정(cap_ratio 0.20·하한 3)에서 일반 출처 상한은 3, low는 1이다.
        되채움이 상한을 무력화하지 않도록 출처를 넉넉히 둔다 - 고를 게 없을 때
        상한을 푸는 것은 기존 계약이고 여기서 검증할 대상이 아니다.
        """
        low_src = uuid4()
        ranked = [_hit(0.99 - i * 0.001, reliability="low", source_id=low_src) for i in range(6)]
        for s_i in range(6):  # 다른 출처 6곳 × 4청크 = 되채움이 필요 없을 만큼 충분
            sid = uuid4()
            ranked += [
                _hit(0.9 - s_i * 0.05 - i * 0.001, reliability="high", source_id=sid)
                for i in range(4)
            ]
        kept = _cap_per_source(ranked, cap=12)
        assert sum(1 for h in kept if h.source_id == low_src) == 1
        assert len(kept) == 12

    def test_single_low_source_still_fills_when_nothing_else(self):
        """자료가 그것뿐이면 상한이 근거를 굶기지 않는다 - 되채움 계약은 유지된다."""
        only = uuid4()
        ranked = [_hit(0.9 - i * 0.01, reliability="low", source_id=only) for i in range(8)]
        assert len(_cap_per_source(ranked, cap=6)) == 6
