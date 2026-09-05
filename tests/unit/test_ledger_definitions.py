"""정의 대장 — 번호·라벨 계열의 추출·주입·절 간 불일치 조인.

2026-09-06 철강 4장 실측: 1.1이 "문제·이슈 ①통상·탄소규제 압박 …"을 세웠는데 병렬로
쓴 1.2·1.3이 회의자료의 다른 4축("①탄소비용 현실화 …")으로 번호를 갈아 끼웠다.
사실 대장은 값만 넘겼고 정의(번호 체계)는 넘기지 않았던 구멍이다. 표본은 그 절들의
실제 문체(개조식·표·불릿·prose)를 그대로 흉내 낸다.
"""

from __future__ import annotations

from src.services.ledger import (
    definition_conflicts,
    extract_definitions,
    extract_entries,
    format_injection,
    injectable,
    join_conflicts,
    select_for_refs,
)

DEFINER = """□ 앞의 논거를 4개 문제·이슈로 종합하면 다음과 같음

- ① 통상·탄소규제 압박의 현실화 — 수출 물량 상한과 톤당 탄소비용이 동시에 구속되는 문제
- ② 전환기 감축수단 공백 — 수소환원제철 실증 전까지 감축수단이 비는 문제
- ③ 고부가 전환 지체 및 신수요 대응 공백 — 특수강 비중 격차와 신수요 미대응
- ④ 수요-공급·지역 생태계 및 제도-재정 갭 — 제도는 완비됐으나 재정이 비어 있음

""" + (
    "ㅇ 동 사업은 ①저탄소 철강 공정·제품 혁신, ②고부가 철강재 개발, "
    "③수요-공급기업 상생 협력모델 지원, ④철강특구 경쟁력 강화 기술개발 지원의 "
    "4개 내역사업으로 구성됨(출처 16)\n\n"
    "□ 문제·이슈 ①~④와 내역사업 ①~④의 대응 관계를 매트릭스로 정리한 결과\n\n"
    "| 구분 | 내역사업 ① 저탄소 공정·제품 혁신 | 내역사업 ② 고부가 철강재 개발 "
    "| 내역사업 ③ 상생 협력모델 |\n"
    "|------|------|------|------|\n"
    "| ① 통상·탄소규제 압박 | 톤당 탄소집약도 저감 | 톤당 단가 상향 | 판로 확보 |\n"
    "| ② 전환기 감축수단 공백 | 브릿지 기술 | - | - |\n"
    "| ③ 고부가 전환 지체 | - | 특수강 개발 | - |\n"
    "| ④ 생태계·제도-재정 갭 | - | - | 공동 R&D |\n"
)

FOLLOWER = """□ 문제·이슈 ①~④는 각각 특정 목표축과 내역사업에 연결되어 해소됨

| 문제·이슈 | 목표축 | 내역사업 |
|------|------|------|
| ① 탄소비용 현실화 | 탄소규제 선제 대응 | 내역① 저탄소 철강 공정·제품 혁신 |
| ② 범용재 중심 구조 | 고부가 전환 가속화 | 내역② 고부가 철강재 개발 |
| ③ 사업화 단절 | 기술사업화 | 내역③ 상생 협력모델 |
| ④ 지역 생태계 위기 | 공급망 내재화 | 내역④ 철강특구 |
"""


def _by_name(entries):
    return {e["metric"]: e["qualifiers"]["labels"] for e in entries}


class TestExtract:
    def test_bullets_win_over_table_abbreviations(self):
        got = _by_name(extract_definitions(DEFINER, "1.1"))
        assert got["문제·이슈"] == [
            "통상·탄소규제 압박의 현실화",
            "전환기 감축수단 공백",
            "고부가 전환 지체 및 신수요 대응 공백",
            "수요-공급·지역 생태계 및 제도-재정 갭",
        ]

    def test_prose_series_named_by_trailing_count_phrase(self):
        got = _by_name(extract_definitions(DEFINER, "1.1"))
        assert got["내역사업"] == [
            "저탄소 철강 공정·제품 혁신",
            "고부가 철강재 개발",
            "수요-공급기업 상생 협력모델 지원",
            "철강특구 경쟁력 강화 기술개발 지원",
        ]

    def test_table_column_named_by_header(self):
        got = _by_name(extract_definitions(FOLLOWER, "1.2"))
        assert got["문제·이슈"][:2] == ["탄소비용 현실화", "범용재 중심 구조"]

    def test_particle_inside_word_is_not_a_cut(self):
        # '고부가'의 '가'를 조사로 보고 '고부'로 자르던 실측 결함.
        body = "- ① 고부가 전환 지체 — 설명\n- ② 전환기 공백 — 설명\n- ③ 생태계 갭 — 설명\n"
        got = _by_name(extract_definitions("□ 3개 문제·이슈로 종합\n\n" + body, "1.1"))
        assert got["문제·이슈"][0] == "고부가 전환 지체"

    def test_two_items_are_not_a_series(self):
        body = "ㅇ 남은 경쟁변수는 ①톤당 부가가치 제고와 ②톤당 탄소집약도 저감의 두 가지로 좁혀짐\n"
        assert extract_definitions(body, "1.1") == []

    def test_count_labels_are_rejected(self):
        body = "ㅇ 과제 수는 (내역① 5개 + 내역② 7개 + 내역③ 2개 + 내역④ 2개 = 16개)로 집계됨\n"
        assert extract_definitions(body, "1.4") == []

    def test_predicate_tail_is_cut_from_prose(self):
        body = (
            "ㅇ 3대 목표축은 ①탄소규제 선제 대응, ②고부가 전환 가속화, "
            "③기술사업화 및 공급망 내재화로 구성되며 각각이 지표와 연동됨\n"
        )
        got = _by_name(extract_definitions(body, "1.6"))
        assert got["목표축"] == [
            "탄소규제 선제 대응",
            "고부가 전환 가속화",
            "기술사업화 및 공급망 내재화",
        ]

    def test_adverb_is_not_a_series_name(self):
        body = "ㅇ 크게 ①저탄소 전환, ②고부가 개발, ③전략기술 지정으로 나뉨\n"
        assert extract_definitions(body, "1.2") == []

    def test_pointer_mentions_are_not_a_series(self):
        # "내역②는 …"처럼 원문자 뒤가 조사면 정의가 아니라 지시 — 4.2 재작성 실측 오탐.
        body = (
            "ㅇ 내역①은 브릿지 기술, 내역②는 범용강 중심 구조의 탈피, "
            "내역③은 사업화 연계, 내역④는 지역 혁신생태계 조성을 맡음\n"
        )
        assert extract_definitions(body, "1.3") == []

    def test_subtask_numbers_are_not_labels(self):
        body = (
            "ㅇ 5개 중과제(①-1 원료·철원, ①-2 제선·제강, ①-3 정련·연주, ①-4 하공정 에너지)로 구성\n"
        )
        assert extract_definitions(body, "1.5") == []

    def test_extract_entries_carries_definitions(self):
        kinds = {e["source_kind"] for e in extract_entries(DEFINER, "1.1", [])}
        assert "definition" in kinds


class TestInjection:
    def test_definitions_ride_ahead_of_the_value_cap(self):
        facts = [
            {
                "metric": f"m{i}",
                "value": str(i),
                "unit": None,
                "qualifiers": {},
                "section_ref": "1.1",
                "chunk_ids": [],
                "source_kind": "table",
            }
            for i in range(30)
        ]
        picked = injectable([*facts, *extract_definitions(DEFINER, "1.1")])
        assert picked[0]["source_kind"] == "definition"
        assert sum(1 for e in picked if e["source_kind"] == "table") == 10

    def test_metric_ref_still_receives_definitions(self):
        ledger = {"1.1": [*extract_entries(DEFINER, "1.1", [])]}
        entries, _ = select_for_refs(["1.1(없는지표)"], ledger)
        assert any(e["source_kind"] == "definition" for e in entries)

    def test_format_puts_definitions_first_and_keeps_the_earliest(self):
        defs = [*extract_definitions(DEFINER, "1.1"), *extract_definitions(FOLLOWER, "1.2")]
        text = format_injection(defs, {})
        assert text.startswith("앞 절에서 확정된 번호·라벨")
        assert "1.1절 문제·이슈: ① 통상·탄소규제 압박의 현실화" in text
        assert "[1.1]" not in text  # 대괄호 참조는 작성기가 본문에 베낀다
        assert "탄소비용 현실화" not in text  # 같은 이름은 앞 절 것만

    def test_format_without_definitions_is_unchanged_shape(self):
        entry = {
            "metric": "가격 수준",
            "value": "60",
            "unit": "달러",
            "qualifiers": {},
            "section_ref": "3.1",
            "chunk_ids": [],
            "source_kind": "table",
        }
        assert format_injection([entry], {}).startswith("앞 절에서 확정된 값")


class TestConflicts:
    def test_follower_that_renumbers_is_flagged_on_the_later_section(self):
        entries = [*extract_definitions(DEFINER, "1.1"), *extract_definitions(FOLLOWER, "1.2")]
        found = definition_conflicts(entries)
        assert len(found) == 1
        f = found[0]
        assert f["section_ref"] == "1.2"
        assert f["category"] == "절 간 번호·라벨 불일치"
        assert "1.1='전환기 감축수단 공백' vs 1.2='범용재 중심 구조'" in f["detail"]

    def test_abbreviation_is_not_a_conflict(self):
        a = extract_definitions(DEFINER, "1.1")
        later = (
            "ㅇ 4개 내역사업은 ①저탄소 공정·제품 혁신, ②고부가 철강재, "
            "③상생 협력모델, ④철강특구 기술개발로 구성됨\n"
        )
        assert definition_conflicts([*a, *extract_definitions(later, "1.4")]) == []

    def test_descriptive_labels_are_not_compared(self):
        a = extract_definitions(DEFINER, "1.1")
        later = (
            "ㅇ 내역사업은 ①전환기 현 공정 기반 저탄소·고부가 기술로 CBAM 비용을 줄이는 과제, "
            "②범용강 탈피 및 전략 수요산업 맞춤형 철강재 개발 과제, "
            "③수요-공급 공동 R&D 기반 기술개발 과제의 3개 내역사업으로 정리됨\n"
        )
        assert definition_conflicts([*a, *extract_definitions(later, "1.4")]) == []

    def test_numeric_join_ignores_definitions(self):
        entries = [*extract_definitions(DEFINER, "1.1"), *extract_definitions(FOLLOWER, "1.2")]
        assert join_conflicts(entries) == []
