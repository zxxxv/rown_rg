"""저장 직전 결정층 — 마커 3상태 교정·절 내 소거·재규약 계약(2026-09-01 설계 확정).

핵심 계약:
① 3상태 - 교정은 "인용 청크에 없고 팩의 한 청크에 전부 실재"일 때만. 팩 어디에도
   없으면 보류(마커 불변) - 억지 교정은 경고만 하던 종전보다 나쁘다.
② 치환은 주장 단위 안의 마커만 - 표 이웃 셀을 덮으면 안 된다(2026-08-31 실사고).
③ content와 cited_chunk_ids는 함께 움직인다(첫 등장 순서 재규약) - 안 지키면
   조립 재번호에서 절 전체 인용이 밀린다(v6 사고 경로).
"""

from __future__ import annotations

from uuid import uuid4

from src.services.sections.citation_repair import (
    RepairOutcome,
    _local_chunk_map,
    dedup_intra_section,
    repair_citations,
)

A, B, C = uuid4(), uuid4(), uuid4()


class TestRepair3State:
    def test_교정_인용엔_없고_다른_청크에_실재(self) -> None:
        content = "세계 시장은 2026년 1,594억 달러로 전망됨(출처 1)\n\n다른 서술임(출처 2)"
        pool = {A: "무관한 정책 서술", B: "시장 규모는 1,594억 달러(2026년) 수준"}
        out = repair_citations(content, [A, B], pool)
        assert out.n_fixed == 1
        # 마커가 실재 청크(B)의 로컬 번호 2로 교체된다.
        assert "1,594억 달러로 전망됨(출처 2)" in out.content
        # 재규약: 첫 등장 순서 [2, 2] -> 고유 [2] ... 원 2번 문장의 마커도 2 - cited는 [B]
        assert out.cited_chunk_ids[0] == B

    def test_보류_팩_어디에도_없으면_손대지_않는다(self) -> None:
        content = "인도 PLI로 2조 7,106크로르가 배정됨(출처 1)"
        pool = {A: "무관한 서술", B: "다른 무관한 서술"}
        out = repair_citations(content, [A], pool)
        assert out.n_fixed == 0
        assert out.content == content  # 억지 교정 금지
        assert out.held  # 사람·검출기 몫으로 넘긴다

    def test_유지_인용_청크에_실재(self) -> None:
        content = "생산 비중은 72%로 나타남(출처 1)"
        pool = {A: "고로-전로 경로가 세계 생산의 72%를 차지", B: "72%가 여기도 있음"}
        out = repair_citations(content, [A, B], pool)
        assert out.n_fixed == 0 and out.content == content

    def test_외국어_인용_근거도_수치로_판정한다(self) -> None:
        # 수치는 언어 중립이고 자릿수 환산은 number_in_text가 본다 - 옛 '외국어면 판정
        # 불가' 규칙은 환산 이전 것(2026-09-16 실측 326건이 이 규칙에 막혔다).
        content = "연간 700만 톤을 저감함(출처 1)"
        pool = {A: "Stegra eliminates seven million tons of CO2", B: "700만 톤 저감 서술"}
        out = repair_citations(content, [A, B], pool)
        assert out.n_fixed == 1 and "(출처 2)" in out.content

    def test_외국어_인용_근거에_환산_표기로_실재하면_유지(self) -> None:
        content = "시장 규모는 70.5억 달러임(출처 1)"
        pool = {A: "The market reached USD 7.05 billion in 2025", B: "70.5억 달러 서술"}
        out = repair_citations(content, [A, B], pool)
        assert out.n_fixed == 0 and out.content == content and not out.held

    def test_마커가_여럿인_문장은_손대지_않는다(self) -> None:
        content = "두 값 3,200억 원과 45%를 함께 인용함(출처 1)(출처 2)"
        pool = {A: "무관", B: "무관", C: "3,200억 원과 45%가 실재"}
        out = repair_citations(content, [A, B, C], pool)
        assert out.n_fixed == 0 and out.content == content

    def test_새_청크_교정이면_새_로컬_번호를_받고_재규약된다(self) -> None:
        content = "첫 문장 수치 891억 원임(출처 1)\n\n무수치 서술임(출처 1)"
        pool = {A: "무관한 서술", C: "예산 891억 원이 배정"}
        out = repair_citations(content, [A], pool)
        assert out.n_fixed == 1
        assert "(출처 2)" in out.content  # C가 새 번호 2를 받는다
        # 재규약: 첫 등장 [2, 1] 순서로 cited = [C, A]
        assert out.cited_chunk_ids == [C, A]
        mapping = _local_chunk_map(out.content, out.cited_chunk_ids)
        assert mapping == {2: C, 1: A}

    def test_유령_번호가_있으면_통째로_보수적으로_비킨다(self) -> None:
        content = "값 120억임(출처 1) 그리고 딴 값(출처 9)"
        pool = {A: "무관", B: "120억이 실재"}
        out = repair_citations(content, [A], pool)  # 출처 9는 cited 규약 밖
        assert out.content == content and out.n_fixed == 0


class TestIntraDedup:
    def test_복사_수준_뒤_문장을_걷는다(self) -> None:
        dup = (
            "범용재 철강은 대량생산에 의한 원가 절감이 핵심 경쟁력이며 제품 간 성능"
            " 차이가 크지 않아 가격이 선택 요인이 되는 경우가 많음(출처 1)"
        )
        near = (
            "범용재 철강은 대량생산에 의한 원가 절감이 핵심 경쟁력이며, 제품 간 성능"
            " 차이가 크지 않아 가격이 선택 요인이 되는 경우가 많은 것으로 나타남(출처 2)"
        )
        content = f"{dup}\n\n중간의 다른 서술로 두 문장을 떼어 놓음(출처 2)\n\n{near}"
        out = dedup_intra_section(content, [A, B])
        assert out.n_removed == 1
        assert near not in out.content and dup in out.content
        # 재규약: 남은 본문 첫 등장 [1, 2] -> [A, B] 유지
        assert out.cited_chunk_ids == [A, B]

    def test_가드레일_전체의_15퍼센트_넘게는_안_걷는다(self) -> None:
        unit = "동일한 문장이 반복되어 등장하는 사례로 근거 검증 대상이 되는 서술임(출처 1)"
        content = "\n\n".join([unit] * 12)
        out = dedup_intra_section(content, [A])
        # 예산(15%) 안에서만 걷고 나머지는 남긴다 - 조용히 얇아지지 않게.
        assert out.content.count(unit[:20]) >= 10

    def test_참조_포인터는_걷지_않는다(self) -> None:
        p = "동 특별법 및 시행령의 제정·시행 경과와 세부 지원 기준은 1.1절 참조"
        content = f"{p}\n\n실내용 서술이 하나 있음 상세한 근거와 함께(출처 1)\n\n{p}"
        out = dedup_intra_section(content, [A])
        assert out.n_removed == 0

    def test_중복이_없으면_원문_그대로(self) -> None:
        content = "서로 완전히 다른 첫 서술임(출처 1)\n\n두 번째는 정책 맥락을 다룸(출처 2)"
        out = dedup_intra_section(content, [A, B])
        assert out.content == content and out.cited_chunk_ids == [A, B]

    def test_숫자가_다르면_골격이_같아도_지우지_않는다(self) -> None:
        # 연도별 추이 문장은 중복이 아니라 정보다(2026-09-01 검토).
        a = "2024년 국내 철강 부문 매출은 3.2조 원으로 집계되어 완만한 회복세를 보임(출처 1)"
        b = "2025년 국내 철강 부문 매출은 4.1조 원으로 집계되어 완만한 회복세를 보임(출처 1)"
        out = dedup_intra_section(f"{a}\n\n{b}", [A])
        assert out.n_removed == 0

    def test_하위_불릿이_딸린_부모는_지우지_않는다(self) -> None:
        dup = "동일한 핵심 서술이 반복되는 문장으로 검사 표적이 되는 사례임(출처 1)"
        content = (
            f"ㅇ {dup}\n\n중간의 무관한 다른 서술이 하나 들어감(출처 1)\n\n"
            f"ㅇ {dup}\n- 하위 근거가 딸려 있음"
        )
        out = dedup_intra_section(content, [A])
        assert out.n_removed == 0  # 지우면 하위가 고아가 된다

    def test_지시어_후속이_있으면_지우지_않는다(self) -> None:
        dup = "동일한 핵심 서술이 반복되는 문장으로 검사 표적이 되는 사례임(출처 1)"
        content = (
            f"{dup}\n\n중간의 무관한 다른 서술이 하나 들어감(출처 1)\n\n"
            f"{dup}\n이는 앞 문장의 결과를 이어받는 서술임"
        )
        out = dedup_intra_section(content, [A])
        assert out.n_removed == 0

    def test_감사_기록과_예산_플래그가_남는다(self) -> None:
        unit = "동일한 문장이 반복되어 등장하는 사례로 근거 검증 대상이 되는 서술임(출처 1)"
        content = "\n\n".join([unit] * 12)
        out = dedup_intra_section(content, [A])
        assert out.removed and out.removed[0]["score"] >= 0.8
        assert out.budget_exhausted  # 소진은 성공이 아니라 경보 - 층4로 올라간다
        assert "budget_exhausted" in out.audit()


class TestOutcome:
    def test_변경_없음_판별(self) -> None:
        assert not RepairOutcome("x", []).changed
        assert RepairOutcome("x", [], n_fixed=1).changed


class TestIntraDedupEnumerations:
    """2026-09-06 철강 4장 실측: 개요의 총괄 줄과 상세의 열거 줄이 0.85~0.96으로 잡혀
    '확정 개발기술 목록(20개 품목)' 아래가 통째로 지워졌다 — 열거의 재기술은 구조다."""

    def test_라벨_콜론_열거는_남긴다(self) -> None:
        overview = (
            "①-1 저탄소 원료·철원 전환: 부산물 순환원료, 철스크랩 선별 디지털화, DRI/HBI,"
            " 저탄소 부원료, 바이오카본, 청록수소 등 6개 품목(출처 1)"
        )
        listing = (
            "원료·철원 구간: 철강 부산물 기반 저탄소 순환원료 제조, 철스크랩 고도 선별·품질관리"
            " 디지털화, DRI/HBI 제조·활용 공정, 저탄소 부원료, 바이오카본, 청록수소(출처 1)"
        )
        content = f"{overview}\n\n중간의 다른 서술이 하나 있음 근거와 함께(출처 1)\n\n{listing}"
        out = dedup_intra_section(content, [A])
        assert out.n_removed == 0
        assert listing in out.content
        assert out.n_kept_enumerations >= 1
        assert out.audit().get("kept_enumerations") == out.n_kept_enumerations

    def test_쉼표_나열_열거는_남긴다(self) -> None:
        a = (
            "내역②는 건설·인프라용 고부가강, 로봇·모터용 특수강, 자동차·모빌리티용 특수강,"
            " 방산·항공·조선용 특수강, 에너지·플랜트용 특수강의 5개 중과제로 구성됨(출처 1)"
        )
        b = (
            "내역② 고부가 철강재 개발은 건설·인프라용 고부가강, 로봇·모터용 특수강,"
            " 자동차·모빌리티용 특수강, 방산·항공·조선용 특수강, 에너지·플랜트용 특수강으로"
            " 구성됨(출처 1)"
        )
        out = dedup_intra_section(f"{a}\n\n{b}", [A])
        assert out.n_removed == 0

    def test_가운뎃점만_많은_복사_문장은_여전히_걷는다(self) -> None:
        """합성어의 가운뎃점(산·학·연)은 열거 판정에 안 쓴다 — 실제 복사 문장은 계속 잡힌다."""
        dup = (
            "압연·강관·도금·열처리 위주 하공정 중소·중견기업의 경쟁력 약화는 철강산업"
            " 밀집지역의 산업위기와 고용 위축으로 직결되는 구조임(출처 1)"
        )
        near = (
            "압연·강관·도금·열처리 위주 하공정 중소·중견기업의 경쟁력 약화는 철강산업"
            " 밀집지역의 산업위기와 고용 위축으로 직결됨(출처 1)"
        )
        content = f"{dup}\n\n중간의 다른 서술이 하나 있음 근거와 함께(출처 1)\n\n{near}"
        out = dedup_intra_section(content, [A])
        assert out.n_removed == 1


class TestRepairPrecision:
    """교정(마커 이동) 정밀 규칙(2026-09-08 E4 정독: 자동 교정 12건 중 5건이 오귀속 생성)."""

    @staticmethod
    def _run(content: str, cited_text: str, other_text: str):
        from uuid import uuid4

        from src.services.sections.citation_repair import repair_citations

        c1, c2 = uuid4(), uuid4()
        return repair_citations(content, [c1], {c1: cited_text, c2: other_text}), c1, c2

    def test_ordinal_is_not_a_number(self):
        r, c1, _ = self._run(
            "제2차 탄소중립 추진위원회가 17대 기술을 선정함(출처 1)",
            "탄소중립 추진위원회 17대 핵심기술 선정",
            "2차 산업혁명과 2% 성장",
        )
        assert r.n_fixed == 0 and r.cited_chunk_ids == [c1]

    def test_section_number_is_not_a_number(self):
        r, c1, _ = self._run(
            "인식상 기술수준 평가(3.3.2 참조)와 정합적임(출처 1)",
            "기술수준 평가 결과 정합",
            "3.3.2 항목",
        )
        assert r.n_fixed == 0

    def test_substring_number_does_not_match(self):
        r, c1, _ = self._run(
            "③-2-A 매칭 14건으로 집계됨(출처 1)",
            "매칭 결과 13건",
            "설문 114건 응답",
        )
        assert r.n_fixed == 0

    def test_short_bare_percent_is_held_not_moved(self):
        r, c1, _ = self._run(
            "고부가 강종 비중은 10% 내외에 정체됨(출처 1)",
            "고부가 강종 비중 정체",
            "수익률 10% 달성",
        )
        assert r.n_fixed == 0 and "10%" in r.held

    def test_distinctive_number_still_moves(self):
        r, c1, c2 = self._run(
            "수소환원제철 실증 사업비는 8,849.6억 원임(출처 1)",
            "실증 사업 추진",
            "총사업비 8,849.6억 원(국비 6,000억)",
        )
        assert r.n_fixed == 1 and c2 in r.cited_chunk_ids


class TestRepairDecision:
    """후보 유일·앵커·같은 자료·앞 절 청크 — 2026-09-16 알츠하이머 정독 처방(보류 28건 중
    후보가 팩에 하나뿐인 계급은 작성 직후 되돌려도 안전하다)."""

    def test_짧은_수치_둘이_한_청크에_유일하면_옮긴다(self) -> None:
        content = "상위 5개사가 점유율의 약 61~66%를 차지하는 과점 구조임(출처 1)"
        pool = {A: "경쟁 구조 서술", B: "top five hold 61-66% of the market", C: "무관 66% 언급"}
        out = repair_citations(content, [A, B, C], pool)
        assert out.n_fixed == 1 and "(출처 2)" in out.content

    def test_짧은_수치_하나는_유일해도_보류(self) -> None:
        content = "허가 지연 항목은 RPN 25로 최고 점수를 기록함(출처 1)"
        pool = {A: "허가 지연 서술", B: "점수 25점 기록"}
        out = repair_citations(content, [A, B], pool)
        assert out.n_fixed == 0 and "25" in out.held

    def test_짧은_수치_조합이_여러_자료에_있으면_보류(self) -> None:
        content = "상위 5개사가 점유율의 약 61~66%를 차지함(출처 1)"
        pool = {A: "경쟁 구조 서술", B: "61-66% 점유", C: "61~66% 언급"}
        s1, s2 = uuid4(), uuid4()
        # B가 인용 청크(A)와 같은 자료면 같은 자료 실재 = 유지(보류도 교정도 아니다).
        out = repair_citations(content, [A, B, C], pool, source_of={A: s1, B: s1, C: s2})
        assert out.n_fixed == 0 and not out.held
        # 세 청크가 전부 다른 자료면 앵커 없는 짧은 조합은 결정 불가 = 보류.
        out2 = repair_citations(content, [A, B, C], pool, source_of={A: uuid4(), B: s1, C: s2})
        assert out2.n_fixed == 0 and "61" in out2.held

    def test_앵커가_있으면_후보가_여럿이어도_옮기고_이미_인용한_청크를_고른다(self) -> None:
        content = "사업비는 1,987억 원 규모임(출처 1)\n\n다른 서술임(출처 3)"
        pool = {A: "무관", B: "총 1,987억 원 투입(의견서 인용)", C: "정부 R&D 1,987억 원 규모 사업"}
        out = repair_citations(content, [A, C], pool)
        assert out.n_fixed == 1 and "1,987억 원 규모임(출처 3)" in out.content
        assert out.fixed[0]["candidates"] == 2

    def test_같은_자료의_다른_청크에_실재하면_유지(self) -> None:
        content = "시장은 2035년 279억 달러에 달함(출처 1)"
        pool = {A: "시장 전망 서술", B: "2035년 279억 달러 전망", C: "279억 달러 언급"}
        s1 = uuid4()
        out = repair_citations(content, [A], pool, source_of={A: s1, B: s1, C: uuid4()})
        assert out.n_fixed == 0 and out.content == content and not out.held

    def test_자리_단위_수는_환산_표기_청크로_옮긴다(self) -> None:
        content = (
            "미국 시장은 2025년 20억 7,000만 달러에서 2035년 52억 8,000만 달러로 확대됨(출처 1)"
        )
        pool = {
            A: "미국 시장 서술",
            B: "US market USD 2.07 billion in 2025 to USD 5.28 billion by 2035",
        }
        out = repair_citations(content, [A, B], pool)
        assert out.n_fixed == 1 and "(출처 2)" in out.content

    def test_새_번호는_다음_빈_번호가_아니라_팩_위치다(self) -> None:
        content = "검사당 320유로의 잠정 급여가 승인됨(출처 1)"
        pool = {A: "급여 서술", B: "무관", C: "G-BA approved 320 euros per test"}
        out = repair_citations(content, [A], pool)
        assert "(출처 3)" in out.content and out.cited_chunk_ids == [C]

    def test_앞_절_청크는_팩_뒤_위치_번호를_받는다(self) -> None:
        content = "검사당 320유로의 잠정 급여가 승인됨(출처 1)"
        pool = {A: "급여 서술", B: "무관"}
        P = uuid4()
        out = repair_citations(content, [A], pool, extra_pool={P: "G-BA 320 euro per test"})
        assert "(출처 3)" in out.content and out.cited_chunk_ids == [P]
        assert out.fixed[0].get("prior_chunk") is True

    def test_번호가_팩_위치와_어긋난_초안은_앞_절_청크를_안_쓴다(self) -> None:
        content = "검사당 320유로의 잠정 급여가 승인됨(출처 2)"  # 2번이 A를 가리킨다(위치 불일치)
        pool = {A: "급여 서술", B: "무관"}
        P = uuid4()
        out = repair_citations(content, [A], pool, extra_pool={P: "G-BA 320 euro per test"})
        assert out.n_fixed == 0 and "320" in out.held
