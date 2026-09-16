"""결정층 후보 선택에서 이전 판 보고서는 1차 자료보다 뒤 — 자기 인용 순환을 부추기지 않는다."""

from __future__ import annotations

from uuid import uuid4

from src.services.sections.citation_repair import repair_citations


def test_primary_beats_prior_draft_when_both_have_the_number() -> None:
    a, prior, primary = uuid4(), uuid4(), uuid4()
    content = "사업비는 1,987억 원 규모임(출처 1)"
    pool = {
        a: "무관한 서술",
        prior: "이전 판: 사업비 1,987억 원 규모(어휘 겹침 큼) 사업비 규모 사업비",
        primary: "정부 R&D 총 1,987억 원",
    }
    out = repair_citations(content, [a], pool, deprioritize={prior})
    assert out.n_fixed == 1 and out.cited_chunk_ids == [primary]


def test_prior_draft_still_wins_when_it_is_the_only_candidate() -> None:
    a, prior = uuid4(), uuid4()
    content = "사업비는 1,987억 원 규모임(출처 1)"
    pool = {a: "무관한 서술", prior: "이전 판: 사업비 1,987억 원 규모"}
    out = repair_citations(content, [a], pool, deprioritize={prior})
    assert out.n_fixed == 1 and out.cited_chunk_ids == [prior]
