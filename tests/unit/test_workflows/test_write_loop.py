"""write 루프 오케스트레이션 검증 — fake retriever + stub LLM으로 DB/네트워크 없이 완결."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from src.clients.llm.base import CompletionRequest, CompletionResponse
from src.core.config import settings
from src.core.state import ProjectState
from src.core.types import (
    CheckSeverity,
    GateResult,
    RetrievedChunk,
    SectionCandidate,
    SectionCandidateSet,
    SectionDraft,
    SectionPlan,
    StaticCheckReport,
)
from src.workflows import cancel
from src.workflows.cancel import RunCancelled
from src.workflows.write_loop import (
    apply_selection,
    check_assembled,
    overlay_working_copy,
    qa_select_payload,
    run_write_loop,
)


@pytest.fixture(autouse=True)
def _parallel_default(monkeypatch):
    """병렬 계약 테스트는 옛 기본(병렬 작성)을 전제한다 - 누적 문맥이 기본이 된 뒤(2026-09-08)
    명시 고정. 누적 테스트(TestCumulativeContext)는 안에서 True로 다시 켠다."""
    monkeypatch.setattr(settings, "write_cumulative_context", False)


class _StubClient:
    """모든 호출에 같은 텍스트를 돌려주는 가짜 LLMClient."""

    def __init__(self, text: str) -> None:
        self._text = text
        self.calls: list[CompletionRequest] = []

    async def complete(self, request: CompletionRequest) -> CompletionResponse:
        self.calls.append(request)
        return CompletionResponse(
            content=self._text,
            input_tokens=1,
            output_tokens=1,
            model=request.model,
            stop_reason="stop",
        )


def _hard(check: str, passed: bool) -> GateResult:
    return GateResult(check=check, severity=CheckSeverity.HARD, passed=passed)


def _candset(section_id, n: int = 2) -> SectionCandidateSet:
    """모두 HARD 통과하는 후보 n개 묶음."""
    cands = [
        SectionCandidate(
            draft=SectionDraft(section_id=section_id, content=f"후보{i}", cited_chunk_ids=[]),
            report=StaticCheckReport(results=[_hard("renderable", True)]),
        )
        for i in range(n)
    ]
    return SectionCandidateSet(section_id=section_id, candidates=cands)


# ---------- 사실 대장 + builds_on (적립·배치·주입) ----------


class TestLedgerAndBuildsOn:
    def _chunk(self) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id=uuid4(), source_id=uuid4(), content="근거 본문 " * 60, score=0.9
        )

    async def test_completed_section_accrues_ledger_entries(self):
        """절 완료 직후 확정값이 meta.ledger_entries로 적립된다 - 마커는 로컬 번호."""
        s1 = SectionPlan(chapter_number=4, section_number=1, title="예산")
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[s1])
        chunk = self._chunk()

        async def retrieve(section):
            return [chunk]

        body = (
            "본문 서술이 길게 이어집니다. " * 20
            + "\n| 구분 | 값 |\n|---|---|\n| 총사업비 | 1.2조 원 (출처 1) |\n"
        )
        result = await run_write_loop(state, retrieve=retrieve, client=_StubClient(body), n=1)
        meta = result.section_meta[s1.section_id]
        entries = meta.get("ledger_entries") or []
        assert any(e["metric"] == "총사업비" and e["value"] == "1.2" for e in entries)
        # 로컬 마커 1 -> 풀의 첫 청크 id로 해소
        target = next(e for e in entries if e["metric"] == "총사업비")
        assert str(chunk.chunk_id) in target["chunk_ids"]

    async def test_dependent_section_receives_injection(self):
        """builds_on 절은 앞 배치의 확정값을 guidance로 받고, 원 청크가 풀에 덧붙는다."""
        s1 = SectionPlan(chapter_number=4, section_number=1, title="예산")
        s5 = SectionPlan(chapter_number=4, section_number=5, title="시사점", builds_on=["4.1"])
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[s1, s5])
        base = self._chunk()
        loaded: list[list] = []

        async def retrieve(section):
            return [base] if section.section_number == 1 else [self._chunk()]

        async def chunk_loader(ids):
            loaded.append(list(ids))
            return [
                RetrievedChunk(chunk_id=i, source_id=uuid4(), content="원 근거", score=1.0)
                for i in ids
            ]

        class _CapturingClient(_StubClient):
            def __init__(self, text):
                super().__init__(text)
                self.systems: dict[str, str] = {}

        body = (
            "본문 서술이 길게 이어집니다. " * 20
            + "\n| 구분 | 값 |\n|---|---|\n| 총사업비 | 1.2조 원 (출처 1) |\n"
        )
        stub = _CapturingClient(body)
        result = await run_write_loop(
            state, retrieve=retrieve, client=stub, n=1, chunk_loader=chunk_loader
        )
        assert len(result.section_candidates) == 2
        # 주입 블록이 프롬프트 어딘가에 실렸다 - 확정값 문구로 확인
        joined = "\n".join(
            (r.system or "") + "\n" + "\n".join(m.content for m in r.messages) for r in stub.calls
        )
        assert "앞 절에서 확정된 값" in joined
        assert "총사업비: 1.2조원" in joined.replace("1.2조 원", "1.2조원") or "총사업비" in joined
        # 원 청크 로드가 실제로 일어났다(같은 풀에 있으면 생략될 수 있어 base 기준)
        assert loaded and str(base.chunk_id) in [str(x) for x in loaded[0]]

    async def test_missing_dependency_warns_but_proceeds(self):
        """대상 절이 확정값을 못 남겨도 의존 절은 막히지 않는다(절 격리 원칙)."""
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        s2 = SectionPlan(chapter_number=1, section_number=2, title="종합", builds_on=["1.1"])
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[s1, s2])

        async def retrieve(section):
            return [self._chunk()]

        # 표·명시 값이 없는 본문 -> 1.1의 대장이 빈다
        result = await run_write_loop(
            state, retrieve=retrieve, client=_StubClient("서술만 있는 본문 [1] " * 30), n=1
        )
        assert len(result.section_candidates) == 2
        meta = result.section_meta[s2.section_id]
        assert meta.get("ledger_inject_warnings")

    async def test_kept_meta_seeds_ledger_on_resume(self):
        """증분 재개 - 건너뛴 완성 절의 대장이 state.section_meta로 들어와 주입된다."""
        s5 = SectionPlan(chapter_number=4, section_number=5, title="시사점", builds_on=["4.1"])
        kept_id = uuid4()
        state = ProjectState(
            user_id=uuid4(),
            topic="주제",
            section_plan=[s5],
            section_meta={
                kept_id: {
                    "ledger_entries": [
                        {
                            "metric": "총사업비",
                            "value": "1.2",
                            "unit": "조원",
                            "qualifiers": {},
                            "section_ref": "4.1",
                            "chunk_ids": [],
                            "source_kind": "table",
                        }
                    ]
                }
            },
        )

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 [1] " * 30)
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        assert len(result.section_candidates) == 1
        joined = "\n".join(
            (r.system or "") + "\n".join(m.content for m in r.messages) for r in stub.calls
        )
        assert "앞 절에서 확정된 값" in joined


# ---------- run_write_loop (검색→생성→게이트 통합) ----------


class TestRunWriteLoop:
    async def test_produces_gated_candidates_per_section(self):
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        s2 = SectionPlan(chapter_number=2, section_number=1, title="분석")
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[s1, s2])
        chunk = RetrievedChunk(
            chunk_id=uuid4(), source_id=uuid4(), content="근거 본문 " * 60, score=0.9
        )

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            return [chunk]

        # 길게 → bounds 통과, [1] → chunk 인용 resolves.
        stub = _StubClient("이 섹션의 본문입니다. [1] " * 30)
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=2)

        assert len(result.section_candidates) == 2
        for cset in result.section_candidates:
            assert len(cset.candidates) == 2
            assert len(cset.survivors) == 2  # 전부 HARD 통과
            assert cset.candidates[0].draft.cited_chunk_ids == [chunk.chunk_id]

    async def test_records_evidence_meta_per_section(self):
        """재료 지표는 본문이 아니라 state.section_meta로 — 화면 배지의 유일한 출처."""
        rich = SectionPlan(chapter_number=1, section_number=1, title="풍부", analysts=["정책동향"])
        poor = SectionPlan(chapter_number=1, section_number=2, title="빈약", analysts=["정책동향"])
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[rich, poor])

        def _chunk() -> RetrievedChunk:
            return RetrievedChunk(
                chunk_id=uuid4(), source_id=uuid4(), content="근거 본문 " * 60, score=0.9
            )

        many = [_chunk() for _ in range(40)]

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            return many if section.title == "풍부" else [_chunk()]

        result = await run_write_loop(
            state, retrieve=retrieve, client=_StubClient("본문 [1] " * 30), n=1
        )
        assert result.section_meta[rich.section_id]["evidence_count"] == 40
        assert result.section_meta[rich.section_id]["volume_scaled"] is False
        assert result.section_meta[poor.section_id]["evidence_count"] == 1
        assert result.section_meta[poor.section_id]["volume_scaled"] is True

    async def test_empty_plan_yields_no_candidates(self):
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[])

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            return []

        result = await run_write_loop(state, retrieve=retrieve, client=_StubClient("x"), n=2)
        assert result.section_candidates == []


# ---------- run_write_loop 병렬화 (순서·동일성·상한·취소) ----------


def _mk_state(titles: list[str]) -> tuple[ProjectState, RetrievedChunk]:
    plans = [
        SectionPlan(chapter_number=i + 1, section_number=1, title=t) for i, t in enumerate(titles)
    ]
    state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plans)
    chunk = RetrievedChunk(
        chunk_id=uuid4(), source_id=uuid4(), content="근거 본문 " * 60, score=0.9
    )
    return state, chunk


class TestRunWriteLoopParallel:
    async def test_output_in_plan_order_despite_reversed_completion(self):
        """앞 절이 느려 완료 순서가 뒤집혀도 결과는 plan 순서 — gather 입력 순서 보존."""
        state, chunk = _mk_state(["느린절", "빠른절"])
        completed: list[str] = []

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            if section.title == "느린절":
                await asyncio.sleep(0.05)
            completed.append(section.title)
            return [chunk]

        result = await run_write_loop(
            state, retrieve=retrieve, client=_StubClient("본문입니다. [1] " * 30), n=1
        )
        assert completed == ["빠른절", "느린절"]  # 실제로 병렬로 돌았다
        assert [cs.section_id for cs in result.section_candidates] == [
            p.section_id for p in state.section_plan
        ]
        assert list(result.section_meta) == [p.section_id for p in state.section_plan]

    async def test_parallel_result_equals_serial(self, monkeypatch):
        """같은 입력이면 동시성 1(직렬)과 4(병렬)의 산출이 내용까지 동일하다."""
        state, chunk = _mk_state(["개요", "분석", "전망"])

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            return [chunk]

        stub = _StubClient("이 섹션의 본문입니다. [1] " * 30)

        def _essence(result: ProjectState) -> list[tuple]:
            return [
                (
                    cs.section_id,
                    [c.draft.content for c in cs.candidates],
                    [c.draft.cited_chunk_ids for c in cs.candidates],
                )
                for cs in result.section_candidates
            ]

        monkeypatch.setattr(settings, "write_section_concurrency", 1)
        serial = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        monkeypatch.setattr(settings, "write_section_concurrency", 4)
        parallel = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)

        assert _essence(serial) == _essence(parallel)
        assert serial.section_meta == parallel.section_meta

    async def test_semaphore_caps_concurrency(self, monkeypatch):
        """동시 실행 절 수가 write_section_concurrency를 넘지 않는다(그리고 병렬이긴 하다)."""
        monkeypatch.setattr(settings, "write_section_concurrency", 2)
        state, chunk = _mk_state([f"{i}절" for i in range(6)])
        active = 0
        peak = 0

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return [chunk]

        await run_write_loop(
            state, retrieve=retrieve, client=_StubClient("본문입니다. [1] " * 30), n=1
        )
        assert peak == 2

    async def test_cancel_stops_queued_sections(self, monkeypatch):
        """작성 중 취소 — 큐에 있던 절은 시작 전에 멈추고 RunCancelled가 올라간다."""
        monkeypatch.setattr(settings, "write_section_concurrency", 1)
        state, chunk = _mk_state(["첫절", "둘째절", "셋째절"])
        retrieved: list[str] = []

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            retrieved.append(section.title)
            if section.title == "첫절":
                cancel.request(state.project_id)
            return [chunk]

        try:
            with pytest.raises(RunCancelled):
                await run_write_loop(
                    state, retrieve=retrieve, client=_StubClient("본문입니다. [1] " * 30), n=1
                )
        finally:
            cancel.clear(state.project_id)
        assert retrieved == ["첫절"]  # 뒤 절들은 시작조차 안 했다

    async def test_cancel_aborts_inflight_sibling(self, monkeypatch):
        """취소 전파 시 진행 중이던 다른 절 태스크도 실제로 중단(cancel)된다."""
        monkeypatch.setattr(settings, "write_section_concurrency", 2)
        state, chunk = _mk_state(["막힌절", "신호절", "대기절"])
        blocked = asyncio.Event()
        aborted = asyncio.Event()

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            if section.title == "막힌절":
                blocked.set()
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    aborted.set()
                    raise
            if section.title == "신호절":
                await blocked.wait()
                cancel.request(state.project_id)
            return [chunk]

        try:
            with pytest.raises(RunCancelled):
                await run_write_loop(
                    state, retrieve=retrieve, client=_StubClient("본문입니다. [1] " * 30), n=1
                )
        finally:
            cancel.clear(state.project_id)
        assert aborted.is_set()


# ---------- 절 단위 실패 비삼킴 (2026-08-13 실사고 재발 방지) ----------


class TestSectionFailureSurfacing:
    """빈 절·토막 절이 '완성' 뒤에 숨지 않는다 — 실패는 meta에 기록되고 절만 격리된다."""

    async def test_llm_error_isolated_to_failed_section(self):
        """한 절의 LLM 실패(백오프 소진)가 다른 절의 완성을 버리지 않는다."""
        from src.clients.llm.exceptions import LLMAPIError

        state, chunk = _mk_state(["정상절", "실패절"])

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            return [chunk]

        class _FailOne(_StubClient):
            async def complete(self, request: CompletionRequest) -> CompletionResponse:
                if "실패절" in request.messages[0].content:
                    raise LLMAPIError("overloaded (모의)")
                return await super().complete(request)

        result = await run_write_loop(
            state, retrieve=retrieve, client=_FailOne("본문입니다. [1] " * 30), n=1
        )
        ok_plan, bad_plan = state.section_plan
        by_id = {cs.section_id: cs for cs in result.section_candidates}
        assert by_id[ok_plan.section_id].survivors  # 정상 절은 산다
        assert by_id[bad_plan.section_id].candidates == []  # 실패 절은 빈 묶음
        meta = result.section_meta[bad_plan.section_id]
        assert meta["write_failed"] is True
        assert "LLM 호출 실패" in meta["fail_detail"]
        # 조립 게이트가 이 상태를 실패로 본다 — completed로 못 넘어간다.
        from src.workflows.write_loop import auto_select_survivors

        _, gate = check_assembled(auto_select_survivors(result))
        assert gate.passed is False

    async def test_truncated_response_excluded_and_recorded(self):
        """max_tokens 컷 토막은 후보에서 제외되고(재생성 1회 포함) 실패로 기록된다."""

        class _Truncated(_StubClient):
            async def complete(self, request: CompletionRequest) -> CompletionResponse:
                self.calls.append(request)
                return CompletionResponse(
                    content="문장 중간에 끊긴 본문 (출처 ",
                    input_tokens=1,
                    output_tokens=1,
                    model=request.model,
                    stop_reason="max_tokens",
                )

        state, chunk = _mk_state(["절단절"])

        async def retrieve(section: SectionPlan) -> list[RetrievedChunk]:
            return [chunk]

        stub = _Truncated("")
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        plan = state.section_plan[0]
        cset = result.section_candidates[0]
        assert cset.survivors == []  # 토막이 '완성 절'로 채택되지 않는다
        assert len(stub.calls) == 2  # 원호출 + 재생성 1회
        meta = result.section_meta[plan.section_id]
        assert meta["write_failed"] is True
        assert "미완결" in meta["fail_detail"]


# ---------- qa_select_payload (survivors 필터 + 경고 노출) ----------


class TestQaSelectPayload:
    def test_shows_only_survivors_with_warnings(self):
        section_id = uuid4()
        good = SectionCandidate(
            draft=SectionDraft(section_id=section_id, content="좋은 본문", cited_chunk_ids=[]),
            report=StaticCheckReport(
                results=[
                    _hard("citation_resolves", True),
                    GateResult(
                        check="bounds",
                        severity=CheckSeverity.SOFT,
                        passed=False,
                        detail="너무 짧음",
                    ),
                ]
            ),
        )
        bad = SectionCandidate(
            draft=SectionDraft(section_id=section_id, content="나쁜", cited_chunk_ids=[]),
            report=StaticCheckReport(results=[_hard("citation_resolves", False)]),
        )
        state = ProjectState(
            user_id=uuid4(),
            topic="t",
            section_candidates=[SectionCandidateSet(section_id=section_id, candidates=[good, bad])],
        )
        payload = qa_select_payload(state)
        sections = payload["sections"]
        assert isinstance(sections, list)
        cands = sections[0]["candidates"]
        assert len(cands) == 1  # HARD 실패한 bad 제외
        assert cands[0]["candidate_id"] == str(good.candidate_id)
        assert cands[0]["warnings"][0]["check"] == "bounds"
        assert sections[0]["all_excluded"] is False

    def test_all_excluded_flag(self):
        section_id = uuid4()
        bad = SectionCandidate(
            draft=SectionDraft(section_id=section_id, content="x", cited_chunk_ids=[]),
            report=StaticCheckReport(results=[_hard("renderable", False)]),
        )
        state = ProjectState(
            user_id=uuid4(),
            topic="t",
            section_candidates=[SectionCandidateSet(section_id=section_id, candidates=[bad])],
        )
        payload = qa_select_payload(state)
        sections = payload["sections"]
        assert sections[0]["all_excluded"] is True
        assert sections[0]["candidates"] == []


# ---------- apply_selection + check_assembled ----------


class TestSelectionAndAssembly:
    def test_selection_records_and_assembles_in_plan_order(self):
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        s2 = SectionPlan(chapter_number=2, section_number=1, title="분석")
        cs1, cs2 = _candset(s1.section_id), _candset(s2.section_id)
        state = ProjectState(
            user_id=uuid4(),
            topic="t",
            section_plan=[s1, s2],
            section_candidates=[cs1, cs2],
        )
        selections = {
            str(s1.section_id): str(cs1.candidates[1].candidate_id),
            str(s2.section_id): str(cs2.candidates[0].candidate_id),
        }
        state = apply_selection(state, selections)
        drafts, result = check_assembled(state)
        assert result.passed is True
        # 순서 = plan, 내용 = 선택된 후보
        assert [d.content for d in drafts] == ["후보1", "후보0"]

    def test_missing_selection_fails_structure(self):
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        s2 = SectionPlan(chapter_number=2, section_number=1, title="분석")
        cs1, cs2 = _candset(s1.section_id), _candset(s2.section_id)
        state = ProjectState(
            user_id=uuid4(),
            topic="t",
            section_plan=[s1, s2],
            section_candidates=[cs1, cs2],
        )
        # s2 선택 누락
        state = apply_selection(state, {str(s1.section_id): str(cs1.candidates[0].candidate_id)})
        drafts, result = check_assembled(state)
        assert len(drafts) == 1
        assert result.passed is False
        assert "미작성 절 1개" in result.detail
        assert "2.1" in result.detail


# ---------- overlay_working_copy (검토 중 편집 → 조립 반영) ----------


class TestOverlayWorkingCopy:
    def test_row_content_overrides_candidates(self):
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        cs1 = _candset(s1.section_id)
        state = ProjectState(
            user_id=uuid4(), topic="t", section_plan=[s1], section_candidates=[cs1]
        )
        cited = [uuid4()]
        state = overlay_working_copy(state, {s1.section_id: ("사람이 고친 본문", cited)})
        for cand in state.section_candidates[0].candidates:
            assert cand.draft.content == "사람이 고친 본문"
            assert cand.draft.cited_chunk_ids == cited

    def test_empty_or_missing_row_keeps_candidates(self):
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        s2 = SectionPlan(chapter_number=2, section_number=1, title="분석")
        cs1, cs2 = _candset(s1.section_id), _candset(s2.section_id)
        state = ProjectState(
            user_id=uuid4(), topic="t", section_plan=[s1, s2], section_candidates=[cs1, cs2]
        )
        # s1은 빈 내용(failed 행), s2는 행 없음 — 둘 다 payload 후보 유지
        state = overlay_working_copy(state, {s1.section_id: ("   ", [])})
        assert state.section_candidates[0].candidates[0].draft.content == "후보0"
        assert state.section_candidates[1].candidates[0].draft.content == "후보0"

    def test_row_meta_carried_when_round_has_none(self):
        """행 meta(근거 풀·재번호 흔적)가 이 라운드에 없는 절의 meta가 된다 - 라운드가 안 것이 위.

        E5(2026-09-08): 재개 조립이 행 meta를 모른 채 완성 절을 다시 재번호해 인용을 부쉈다."""
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        s2 = SectionPlan(chapter_number=1, section_number=2, title="현황")
        state = ProjectState(
            user_id=uuid4(),
            topic="t",
            section_plan=[s1, s2],
            section_candidates=[_candset(s1.section_id), _candset(s2.section_id)],
            section_meta={s2.section_id: {"evidence_count": 9}},
        )
        row_meta = {"pool_chunk_ids": ["a"], "citation_chunks": {"3": ["a"]}, "evidence_count": 4}
        state = overlay_working_copy(
            state,
            {
                s1.section_id: ("본문 하나(출처 3)", [], row_meta),
                s2.section_id: ("본문 둘(출처 5)", [], row_meta),
            },
        )
        assert state.section_meta[s1.section_id] == row_meta
        # 라운드가 이미 아는 값은 행이 덮지 않는다
        assert state.section_meta[s2.section_id]["evidence_count"] == 9
        assert state.section_meta[s2.section_id]["citation_chunks"] == {"3": ["a"]}
        # 옛 2-튜플 호출은 그대로 된다
        state = overlay_working_copy(state, {s1.section_id: ("고친 본문", [])})
        assert state.section_candidates[0].candidates[0].draft.content == "고친 본문"

    def test_filled_empty_section_promoted_and_selected(self):
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        empty = SectionCandidateSet(section_id=s1.section_id, candidates=[])
        state = ProjectState(
            user_id=uuid4(), topic="t", section_plan=[s1], section_candidates=[empty]
        )
        state = overlay_working_copy(state, {s1.section_id: ("직접 채운 본문", [])})
        drafts, result = check_assembled(state)
        assert result.passed is True
        assert [d.content for d in drafts] == ["직접 채운 본문"]


# ---------- 서사 사슬 (실험 C: 장 내 순차 + 요약 전달) ----------


class TestNarrativeChain:
    def _chunk(self) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id=uuid4(), source_id=uuid4(), content="근거 본문 " * 60, score=0.9
        )

    def _plan(self) -> list[SectionPlan]:
        return [
            SectionPlan(chapter_number=1, section_number=1, title="현황"),
            SectionPlan(chapter_number=1, section_number=2, title="과제"),
            SectionPlan(chapter_number=2, section_number=1, title="제도개요"),
        ]

    @staticmethod
    async def _fake_summarize(*, label, title, content, **_kw):
        return {"section": label, "title": title, "summary": f"{label} 요약문", "topics": [label]}

    async def test_chapter_mode_passes_same_chapter_summaries_only(self, monkeypatch):
        """1.2는 1.1 요약을 받고, 2.1(다른 장)은 1장 요약을 받지 않는다(장 간 병렬)."""
        monkeypatch.setattr(settings, "write_narrative_chain", "chapter")
        monkeypatch.setattr("src.workflows.write_loop.summarize_section", self._fake_summarize)
        plan = self._plan()
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)

        with_chain = [str(c.messages) for c in stub.calls if "1.1 요약문" in str(c.messages)]
        assert len(with_chain) == 1, "1.1 요약은 1.2 프롬프트에만 실려야 한다"
        assert "과제" in with_chain[0]  # 받은 쪽이 1.2인지 확인
        assert all(
            "요약문" not in str(c.messages) or "1.1 요약문" in str(c.messages) for c in stub.calls
        )
        # 완료 절마다 사슬 엔트리가 meta에 적립된다(재개 복원용)
        for s in plan:
            assert result.section_meta[s.section_id].get("chain_summary", {}).get("section")

    async def test_full_mode_crosses_chapters(self, monkeypatch):
        """full 모드에선 2.1이 1장 요약(1.1·1.2)을 받는다 - 누적 전달."""
        monkeypatch.setattr(settings, "write_narrative_chain", "full")
        monkeypatch.setattr("src.workflows.write_loop.summarize_section", self._fake_summarize)
        plan = self._plan()
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        crossing = [
            str(c.messages)
            for c in stub.calls
            if "1.1 요약문" in str(c.messages) and "1.2 요약문" in str(c.messages)
        ]
        assert len(crossing) == 1, "1.1+1.2 요약을 함께 받는 건 2.1뿐이어야 한다"
        assert "제도개요" in crossing[0]

    async def test_off_mode_never_summarizes(self, monkeypatch):
        """기본(off)에선 요약 호출도 주입도 없다 - A/B 기준선 보존."""
        monkeypatch.setattr(settings, "write_narrative_chain", "off")
        called = []

        async def spy(**kw):
            called.append(kw)
            return None

        monkeypatch.setattr("src.workflows.write_loop.summarize_section", spy)
        plan = self._plan()
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        assert called == []
        assert all("chain_summary" not in result.section_meta[s.section_id] for s in plan)

    async def test_summarize_failure_does_not_block(self, monkeypatch):
        """요약이 전부 실패해도 작성은 완주한다 - 사슬은 보조 정보다."""
        monkeypatch.setattr(settings, "write_narrative_chain", "chapter")

        async def broken(**kw):
            return None

        monkeypatch.setattr("src.workflows.write_loop.summarize_section", broken)
        plan = self._plan()
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        assert len(result.section_candidates) == 3
        assert all(cs.survivors for cs in result.section_candidates)


# ---------- 누적 전문 전달 (실험 E: 전면 순차 + 앞 절 전문 스택) ----------


class TestRewriteInstruction:
    """절 재작성의 편집 지시 — 작성 루프가 직접 받는다(2026-09-08 엔진 일원화).

    지시는 프롬프트(최우선 문구)와 검색 재채점 앵커(direction) 둘 다에 들어가야 한다.
    프롬프트에만 넣으면 지시에 맞는 청크가 근거 풀에 없어 근거 없이 쓰게 된다."""

    async def test_instruction_reaches_prompt_and_search(self):
        s1 = SectionPlan(
            chapter_number=1, section_number=1, title="현황", direction="현황을 정리하라"
        )
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[s1])
        seen: list[str] = []

        async def retrieve(section):
            seen.append(section.direction)
            return [
                RetrievedChunk(chunk_id=uuid4(), source_id=uuid4(), content="근거 " * 50, score=0.9)
            ]

        stub = _StubClient("본문 서술이 이어집니다. " * 30)
        await run_write_loop(
            state, retrieve=retrieve, client=stub, n=1, instruction="일본 사례를 보강해줘"
        )
        prompt = " ".join(m.content for m in stub.calls[0].messages)
        assert "편집 지시(최우선 반영): 일본 사례를 보강해줘" in prompt
        # 검색은 병합된 방향으로 — 원래 방향은 유지하고 지시를 덧댄다
        assert seen == ["현황을 정리하라 — 일본 사례를 보강해줘"]

    async def test_no_instruction_leaves_plan_untouched(self):
        s1 = SectionPlan(
            chapter_number=1, section_number=1, title="현황", direction="현황을 정리하라"
        )
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[s1])
        seen: list[str] = []

        async def retrieve(section):
            seen.append(section.direction)
            return [
                RetrievedChunk(chunk_id=uuid4(), source_id=uuid4(), content="근거 " * 50, score=0.9)
            ]

        stub = _StubClient("본문 서술이 이어집니다. " * 30)
        await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        assert seen == ["현황을 정리하라"]
        assert "편집 지시" not in " ".join(m.content for m in stub.calls[0].messages)


class TestCumulativeContext:
    def _chunk(self) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id=uuid4(), source_id=uuid4(), content="근거 본문 " * 60, score=0.9
        )

    def _plan(self) -> list[SectionPlan]:
        return [
            SectionPlan(chapter_number=1, section_number=1, title="현황"),
            SectionPlan(chapter_number=1, section_number=2, title="과제"),
            SectionPlan(chapter_number=2, section_number=1, title="제도개요"),
        ]

    async def _run(self, monkeypatch, **overrides):
        monkeypatch.setattr(settings, "write_cumulative_context", True)
        monkeypatch.setattr(settings, "write_narrative_chain", "off")
        for key, value in overrides.items():
            monkeypatch.setattr(settings, key, value)
        summarized = []

        async def spy(**kw):
            summarized.append(kw)
            return None

        monkeypatch.setattr("src.workflows.write_loop.summarize_section", spy)
        plan = self._plan()
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        return plan, stub, result, summarized

    async def test_stacks_prior_full_text_in_order(self, monkeypatch):
        """전면 순차로 돌고, 각 절이 앞 절 '전문'을 라벨 달린 메시지로 받는다."""
        plan, stub, result, summarized = await self._run(monkeypatch)
        assert len(stub.calls) == 3
        texts = [" ".join(m.content for m in c.messages) for c in stub.calls]
        # 순차 순서: 1.1(현황) → 1.2(과제) → 2.1(제도개요)
        assert "현황" in texts[0] and "[앞 절" not in texts[0]
        assert "과제" in texts[1] and "[앞 절 1.1 전문]" in texts[1]
        assert "[앞 절 1.2 전문]" not in texts[1]
        assert "제도개요" in texts[2]
        assert "[앞 절 1.1 전문]" in texts[2] and "[앞 절 1.2 전문]" in texts[2]
        # 스택 끝 캐시 경계(단일 호출 경로): [인트로, 절…]의 마지막 인덱스
        assert stub.calls[0].cache_boundaries == []
        assert stub.calls[1].cache_boundaries == [1]
        assert stub.calls[2].cache_boundaries == [2]
        # meta 적립 — 채점이 "몇 절을 받았나"를 본다
        assert result.section_meta[plan[0].section_id]["cumulative_stacked"] == 0
        assert result.section_meta[plan[1].section_id]["cumulative_stacked"] == 1
        assert result.section_meta[plan[2].section_id]["cumulative_stacked"] == 2
        # 서사 사슬(요약)은 off 그대로 — 누적은 요약 콜을 만들지 않는다
        assert summarized == []

    async def test_resume_round_receives_skipped_sections_full_text(self, monkeypatch):
        """증분 재개: 남은 절만 도는 라운드도 건너뛴 완성 절의 전문을 스택으로 받는다.

        E5 실사고(2026-09-08): 크레딧 소진으로 3.1~4.3이 실패한 뒤 재개하면 section_plan이
        남은 절뿐이라 1.1~2.2 전문이 스택에서 통째로 빠졌고, 경고조차 없었다."""
        monkeypatch.setattr(settings, "write_cumulative_context", True)
        monkeypatch.setattr(settings, "write_narrative_chain", "off")
        plan = self._plan()
        done_text = "앞 절에서 확정한 시장 규모는 1,234억 원이다. " * 10
        state = ProjectState(
            user_id=uuid4(),
            topic="주제",
            section_plan=[plan[2]],
            section_meta={plan[0].section_id: {"pool_chunk_ids": []}},
        )

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        result = await run_write_loop(
            state,
            retrieve=retrieve,
            client=stub,
            n=1,
            full_plan=plan,
            resume_texts={plan[0].section_id: done_text, plan[1].section_id: done_text},
        )
        assert len(stub.calls) == 1
        text = " ".join(m.content for m in stub.calls[0].messages)
        assert "[앞 절 1.1 전문]" in text and "[앞 절 1.2 전문]" in text
        assert "1,234" in text
        meta = result.section_meta[plan[2].section_id]
        assert meta["cumulative_stacked"] == 2
        assert "cumulative_missing" not in meta
        # 남은 절만 결과로 나온다 — 건너뛴 절은 행이 정본이라 다시 만들지 않는다.
        assert [c.section_id for c in result.section_candidates] == [plan[2].section_id]

    async def test_prior_cited_chunk_becomes_repair_candidate(self, monkeypatch):
        """앞 절이 인용한 청크는 결정층 교정 후보다(근거팩 밖, 프롬프트엔 안 실린다).

        '정답 풀 부재' 오귀속(2026-09-16 알츠하이머 정독: 320유로 4건) - 누적 전문에서
        받아 쓴 수치의 정답 청크가 이 절 팩에 없어 보류로 끝났다. 번호는 팩 뒤 위치를
        받고 pool_chunk_ids가 같은 순서로 늘어난다(번호 = 풀 위치 규약)."""
        monkeypatch.setattr(settings, "write_cumulative_context", True)
        monkeypatch.setattr(settings, "write_narrative_chain", "off")
        plan = self._plan()[:2]
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)
        prior = RetrievedChunk(
            chunk_id=uuid4(),
            source_id=uuid4(),
            content="독일 G-BA는 검사당 320유로의 잠정 급여를 승인했다. " * 5,
            score=0.9,
        )
        other = RetrievedChunk(
            chunk_id=uuid4(),
            source_id=uuid4(),
            content="무관한 제도 서술이 이어진다. " * 10,
            score=0.9,
        )

        async def retrieve(section):
            return [prior] if section.section_number == 1 else [other]

        async def loader(ids):
            return [c for c in (prior, other) if c.chunk_id in ids]

        class _SeqClient(_StubClient):
            def __init__(self, texts: list[str]) -> None:
                super().__init__("")
                self._texts = texts

            async def complete(self, request):
                self._text = self._texts[len(self.calls)]
                return await super().complete(request)

        stub = _SeqClient(
            [
                "앞 절 서술이 길게 이어집니다. " * 30
                + "검사당 320유로의 잠정 급여가 승인됨(출처 1)",
                "검사당 320유로 급여 사례를 국내 단가 설계의 상한 참조값으로 삼음(출처 1)\n\n"
                + "뒷 절 본문 서술이 길게 이어집니다. " * 30,
            ]
        )
        result = await run_write_loop(
            state, retrieve=retrieve, client=stub, n=1, chunk_loader=loader
        )
        by_id = {c.section_id: c for c in result.section_candidates}
        first = by_id[plan[0].section_id].candidates[0].draft
        assert first.cited_chunk_ids == [prior.chunk_id]  # 1.1은 팩 안에 정답 - 유지
        second = by_id[plan[1].section_id].candidates[0].draft
        assert "(출처 2)" in second.content and second.cited_chunk_ids == [prior.chunk_id]
        meta = result.section_meta[plan[1].section_id]
        assert meta["pool_chunk_ids"] == [str(other.chunk_id), str(prior.chunk_id)]
        assert meta["pool_extended"] == 1
        # 앞 절 청크는 근거팩(프롬프트)에 실리지 않는다 - 교정 후보일 뿐이다.
        assert "G-BA" not in stub.calls[1].messages[-1].content

    async def test_cap_stops_stacking_with_meta(self, monkeypatch):
        """상한 초과분은 얹지 않고(프리픽스 안정) 잘린 사실을 meta에 남긴다."""
        plan, stub, result, _ = await self._run(monkeypatch, write_cumulative_max_chars=10)
        assert all("[앞 절" not in " ".join(m.content for m in c.messages) for c in stub.calls)
        assert result.section_meta[plan[2].section_id]["cumulative_stacked"] == 0
        assert result.section_meta[plan[2].section_id]["cumulative_truncated"] is True

    async def test_cross_negative_list_from_stack(self, monkeypatch):
        """스택 텍스트의 수치·소개 표기가 부정 목록으로 프롬프트에 실린다(E2 단독 변수)."""
        monkeypatch.setattr(settings, "write_cumulative_context", True)
        monkeypatch.setattr(settings, "write_narrative_chain", "off")
        plan = self._plan()
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient(
            "시장 규모는 1,234억 원이며 점유율은 45.6%다. 협의체(Steel Council)가 주관한다. " * 8
        )
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        texts = [" ".join(m.content for m in c.messages) for c in stub.calls]
        assert "이미 쓴 수치" in texts[1] and "1,234" in texts[1] and "45.6%" in texts[1]
        assert "이미 소개된 표기" in texts[1] and "(Steel Council)" in texts[1]
        assert "이미 쓴 수치" not in texts[0]
        neg = result.section_meta[plan[1].section_id]["cross_negative"]
        assert neg["numbers"] >= 2 and neg["entities"] >= 1 and neg["chars"] > 0

    async def test_overflow_folds_oldest_to_digest(self, monkeypatch):
        """예산 초과 시 최고참 절은 통째 탈락이 아니라 요지 한 줄로 강등(하이브리드 창).

        E2 실측: 순수 탈락은 4.2가 못 본 절의 근거를 다시 쓰며 출처가 뒤바뀌는
        비용을 냈다 - 전문이 안 들어가도 '무엇을 다뤘나'는 남긴다."""
        # cap 2600 = 요지 몫 2000 + 전문 예산 600 → 최신 1개(510자)만 전문, 나머지 요지
        plan, stub, result, _ = await self._run(monkeypatch, write_cumulative_max_chars=2_600)
        texts = [" ".join(m.content for m in c.messages) for c in stub.calls]
        assert "[앞 절 1.2 전문]" in texts[2]
        assert "[앞 절 1.1 전문]" not in texts[2]
        assert "요지만 싣는다" in texts[2] and "- 1.1 현황" in texts[2]
        # (A)형 예방 규칙 - 요지 절 내용엔 번호를 새로 달지 말라는 지시가 같이 실린다
        assert "요지만 받은 앞 절(1.1)" in texts[2]
        meta = result.section_meta[plan[2].section_id]
        assert meta["cumulative_folded"] == ["1.1"]
        assert meta["cumulative_stacked"] == 1

    async def test_dynamic_budget_caps_stack_below_window(self, monkeypatch):
        """동적 예산: 창이 작으면 정적 캡이 커도 스택을 얹지 않는다(400 방어).

        옛 정적 캡(16만 자)은 창(20만 토큰)을 넘는 장식이라 재시도 출력 확장 콜에서
        400이 살아 있었다(2026-09-07 검토, E1 4.2절 여유 1.4만 토큰 실측)."""
        plan, stub, result, _ = await self._run(
            monkeypatch, write_context_window_tokens=26_000, write_cumulative_max_chars=999_999
        )
        # 창 26k − 출력 예약 20k − 여유 4k − 고정 입력이면 예산이 0으로 떨어진다
        assert all("[앞 절" not in " ".join(m.content for m in c.messages) for c in stub.calls)
        assert result.section_meta[plan[2].section_id]["cumulative_truncated"] is True

    async def test_off_keeps_flat_requests(self, monkeypatch):
        """기본(off)에선 스택도 경계도 없다 - A팔 기준선 보존."""
        monkeypatch.setattr(settings, "write_cumulative_context", False)
        plan = self._plan()
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        assert all(c.cache_boundaries == [] for c in stub.calls)
        assert all("cumulative_stacked" not in result.section_meta[s.section_id] for s in plan)


# ---------- 순차 승계 (실험 S: 순차 + 승계 지시, 전문 0자) ----------


class TestSequentialHandoff:
    def _chunk(self) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id=uuid4(), source_id=uuid4(), content="근거 본문 " * 60, score=0.9
        )

    def _plan(self) -> list[SectionPlan]:
        return [
            SectionPlan(chapter_number=1, section_number=1, title="현황"),
            SectionPlan(chapter_number=1, section_number=2, title="과제"),
            SectionPlan(chapter_number=2, section_number=1, title="제도개요"),
        ]

    async def test_note_lists_prior_titles_without_full_text(self, monkeypatch):
        """순차로 돌고, 앞 절 '제목 목록'과 승계 지시만 싣는다 - 전문 스택은 없다."""
        monkeypatch.setattr(settings, "write_sequential_handoff", True)
        monkeypatch.setattr(settings, "write_cumulative_context", False)
        monkeypatch.setattr(settings, "write_narrative_chain", "off")
        plan = self._plan()
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        assert len(stub.calls) == 3
        texts = [" ".join(m.content for m in c.messages) for c in stub.calls]
        # 순차 순서 + 노트 내용: 1.1은 노트 없음, 1.2는 1.1 목록, 2.1은 1.1·1.2 목록
        assert "현황" in texts[0] and "이미 완성되어 있다" not in texts[0]
        assert "이미 완성되어 있다" in texts[1] and "- 1.1 현황" in texts[1]
        assert "- 1.2 과제" not in texts[1]
        assert "- 1.1 현황" in texts[2] and "- 1.2 과제" in texts[2]
        # 전문 스택·캐시 경계 없음(E와의 차이가 이 실험의 정의다)
        assert all("[앞 절" not in t for t in texts)
        assert all(c.cache_boundaries == [] for c in stub.calls)
        # meta 적립 - 채점이 "몇 절 목록을 받았나"를 본다
        assert "handoff_note" not in result.section_meta[plan[0].section_id]
        assert result.section_meta[plan[1].section_id]["handoff_note"] == 1
        assert result.section_meta[plan[2].section_id]["handoff_note"] == 2

    async def test_note_carries_design_plan_digest(self, monkeypatch):
        """앞 절의 '다룬 것·확정해 넘긴 것'은 설계 브리프 계획에서 결정적으로 붙는다."""
        monkeypatch.setattr(settings, "write_sequential_handoff", True)
        monkeypatch.setattr(settings, "write_cumulative_context", False)
        monkeypatch.setattr(settings, "write_narrative_chain", "off")
        plan = self._plan()
        state = ProjectState(
            user_id=uuid4(),
            topic="주제",
            section_plan=plan,
            options={
                "_design_plan": {
                    str(plan[0].section_id): {
                        "owns": "CBAM 영향 정량",
                        "establishes": "문제 정의 4개",
                    }
                }
            },
        )

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        texts = [" ".join(m.content for m in c.messages) for c in stub.calls]
        assert "- 1.1 현황 — 다룬 것: CBAM 영향 정량 / 확정해 넘긴 것: 문제 정의 4개" in texts[1]
        # 계획이 없는 절(1.2)은 제목만 - 다이제스트 대시가 붙지 않는다
        assert "- 1.2 과제" in texts[2]
        assert "- 1.2 과제 —" not in texts[2]

    async def test_cumulative_wins_when_both_on(self, monkeypatch):
        """E(누적)가 켜져 있으면 노트는 생략된다 - 인트로가 같은 지시를 담는다."""
        monkeypatch.setattr(settings, "write_sequential_handoff", True)
        monkeypatch.setattr(settings, "write_cumulative_context", True)
        monkeypatch.setattr(settings, "write_narrative_chain", "off")
        plan = self._plan()
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)

        async def retrieve(section):
            return [self._chunk()]

        stub = _StubClient("본문 서술이 길게 이어집니다. " * 30)
        result = await run_write_loop(state, retrieve=retrieve, client=stub, n=1)
        texts = [" ".join(m.content for m in c.messages) for c in stub.calls]
        assert any("[앞 절 1.1 전문]" in t for t in texts)
        assert all("이미 완성되어 있다" not in t for t in texts)
        assert all("handoff_note" not in result.section_meta[s.section_id] for s in plan)


# ---------- 용어 규칙 주입 (term_entries → guidance) ----------


class TestTermInjection:
    def _entry(self, source_id) -> dict:
        return {
            "ko": None,
            "en": "operational commencement",
            "abbr": None,
            "definition": "Supply arrangement start year - equivalent to operational commencement",
            "source_title": "RE100 reporting guidance",
            "source_id": str(source_id),
        }

    async def test_matching_term_reaches_prompt_and_meta(self):
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[s1])
        sid = uuid4()
        chunk = RetrievedChunk(
            chunk_id=uuid4(),
            source_id=sid,
            content="claims with operational commencement before 2024 " * 10,
            score=0.9,
        )

        async def retrieve(section):
            return [chunk]

        client = _StubClient("본문 (출처 1)")
        result = await run_write_loop(
            state, retrieve=retrieve, client=client, n=1, term_entries=[self._entry(sid)]
        )
        prompts = [r.messages[0].content for r in client.calls]
        assert any("용어 규칙" in p and "RE100 reporting guidance의 정의" in p for p in prompts)
        meta = result.section_meta[s1.section_id]
        assert meta.get("term_rules") == ["operational commencement"]

    async def test_unmatched_term_stays_out(self):
        s1 = SectionPlan(chapter_number=1, section_number=1, title="개요")
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=[s1])
        chunk = RetrievedChunk(
            chunk_id=uuid4(), source_id=uuid4(), content="전혀 무관한 근거 본문 " * 20, score=0.9
        )

        async def retrieve(section):
            return [chunk]

        client = _StubClient("본문 (출처 1)")
        result = await run_write_loop(
            state, retrieve=retrieve, client=client, n=1, term_entries=[self._entry(uuid4())]
        )
        assert all("용어 규칙" not in r.messages[0].content for r in client.calls)
        assert "term_rules" not in result.section_meta[s1.section_id]


class TestAutoChartConversion:
    """작성 직후 표 → 차트 변환 — 사람 없이도 그래프가 실리는 유일한 경로."""

    _TABLE = """

표: 주요국 투자 현황
(단위: 억 달러)
| 국가 | 투자액 |
|---|---|
| 미국 | 120 |
| 중국 | 95 |
| 한국 | 30 |
"""

    async def test_적합한_표는_차트가_되어_본문에_남는다(self):
        state, chunk = _mk_state(["개요"])

        async def retrieve(section):
            return [chunk]

        client = _StubClient("본문입니다. [1] " * 30 + self._TABLE)
        result = await run_write_loop(state, retrieve=retrieve, client=client, n=1)

        content = result.section_candidates[0].survivors[0].draft.content
        assert "```chart" in content
        assert "series: 투자액 = 120 | 95 | 30" in content  # 값은 표 셀 그대로
        assert "| 미국 | 120 |" in content  # 원본 표는 펜스 안에 남는다
        assert result.section_meta[state.section_plan[0].section_id]["auto_charts"] == ["bar"]

    async def test_적합하지_않은_표는_그대로_둔다(self):
        """서술 열뿐인 표 — 바꿀 게 없으면 본문도 meta도 건드리지 않는다."""
        state, chunk = _mk_state(["개요"])

        async def retrieve(section):
            return [chunk]

        narrative = """

표: 주요국 동향
| 구분 | 주요 동향 |
|---|---|
| EU | 수소환원제철 가속 |
| 일본 | 시험설비 지원 확대 |
| 한국 | 로드맵 추진 |
"""
        client = _StubClient("본문입니다. [1] " * 30 + narrative)
        result = await run_write_loop(state, retrieve=retrieve, client=client, n=1)

        content = result.section_candidates[0].survivors[0].draft.content
        assert "```chart" not in content
        assert "| EU | 수소환원제철 가속 |" in content
        assert "auto_charts" not in result.section_meta[state.section_plan[0].section_id]

    async def test_사실_대장은_차트가_생겨도_같은_값을_적립한다(self):
        """적립은 변환 전 표를 읽는다 — 스펙 줄이 'series'라는 지표로 쌓이면 안 된다."""
        state, chunk = _mk_state(["개요"])

        async def retrieve(section):
            return [chunk]

        client = _StubClient("본문입니다. [1] " * 30 + self._TABLE)
        result = await run_write_loop(state, retrieve=retrieve, client=client, n=1)

        entries = result.section_meta[state.section_plan[0].section_id]["ledger_entries"]
        metrics = {e["metric"] for e in entries}
        assert "series" not in metrics
        assert {"미국", "중국", "한국"} <= metrics


class TestMarkerInheritance:
    async def test_stack_carries_global_tags(self, monkeypatch):
        """마커 상속: 스택의 앞 절 마커가 (자료 Gn) 전역 태그로 실린다."""
        monkeypatch.setattr(settings, "write_cumulative_context", True)
        monkeypatch.setattr(settings, "write_narrative_chain", "off")
        plan = [
            SectionPlan(chapter_number=1, section_number=1, title="현황"),
            SectionPlan(chapter_number=1, section_number=2, title="과제"),
        ]
        state = ProjectState(user_id=uuid4(), topic="주제", section_plan=plan)
        chunk = RetrievedChunk(
            chunk_id=uuid4(), source_id=uuid4(), content="근거 본문 " * 60, score=0.9
        )

        async def retrieve(section):
            return [chunk]

        async def to_global(ids):
            return {cid: 42 for cid in ids}

        stub = _StubClient("조강 생산은 66백만 톤임(출처 1). " * 20)
        await run_write_loop(
            state, retrieve=retrieve, client=stub, n=1, chunk_to_global_fn=to_global
        )
        second = " ".join(m.content for m in stub.calls[1].messages)
        assert "[앞 절 1.1 전문]" in second
        assert "(자료 G42)" in second
        stack_part = second.split("[앞 절 1.1 전문]")[1].split("작성할 섹션")[0]
        assert "(출처 1)" not in stack_part
