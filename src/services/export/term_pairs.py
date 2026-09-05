"""용어 병기 접기 — "한글(원어)" 쌍은 문서 전체에서 첫 등장만 남기고 이후는 한글만.

작성 규칙("첫 등장에만 병기, 이후 한글만")은 이미 있지만 파트·절 단위로만 먹는다 —
절이 2,250자 파트로 나뉘어 순차 작성되고 뒤 파트는 앞 파트 본문을 못 보니 파트마다
"첫 등장"이 다시 시작하고, 절이 바뀌면 또 시작한다(2026-09-06 철강 4장 실측: CBAM류가
절마다 병기). 지우는 코드가 없어 조립 시점에 결정적으로 접는다(사용자 결정 9/6).

쌍 문법은 색인 채굴(indexing/terms._KO_PAREN_RE)과 같다 — 두 쪽이 다른 규칙을 쓰면
채굴은 됐는데 접히지 않는(또는 그 반대) 어긋남이 생긴다. 접는 기준은 (한글, 원어)
정규화 키다: 같은 한글에 다른 원어가 붙으면(표기 요동) 각각 첫 등장을 남겨 대조 검사
(qa/term_notation)의 증거를 지우지 않는다. 약어표(export/glossary)는 첫 등장으로
만들므로 영향이 없다.
"""

from __future__ import annotations

import re

from src.services.indexing.terms import _KO_PAREN_RE, _looks_abbr

# 접지 않는 자리 — 표 머리행·헤딩은 독립적으로 읽히는 자리라 병기가 남아 있는 편이 낫다.
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")
_TABLE_HEADER_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_RULE_RE = re.compile(r"^\s*\|?\s*:?-{2,}")
_CHART_FENCE = "```chart"


def _keys(ko: str, inner: str) -> set[tuple[str, str]]:
    """쌍의 정규화 키들 — 한글은 괄호 바로 앞 낱말만 쓴다.

    채굴 문법의 ko는 앞말을 최대 3개까지 물고 온다("확인된 고부가 유형 제안은 기술성숙도")
    — 그대로 키에 쓰면 문장마다 키가 달라져 접히지 않는다(실측: 9회 중 1회만 접힘).
    원어가 "Technology Readiness Level, TRL"처럼 풀네임+약어면 약어 키도 함께 적립해
    뒤의 "기술성숙도(TRL)"도 접는다.
    """
    head = ko.split()[-1] if ko.split() else ko
    norm_inner = re.sub(r"[\s.,]", "", inner).lower()
    keys = {(head, norm_inner)}
    parts = [x.strip() for x in inner.split(",") if x.strip()]
    if len(parts) >= 2 and _looks_abbr(parts[-1]):
        keys.add((head, parts[-1].lower()))
    return keys


def collapse_term_pairs(texts: list[str]) -> list[str]:
    """절 본문 목록(문서 순서) → 같은 병기 쌍의 두 번째 이후를 한글만으로 바꾼 목록.

    표 머리행(표 첫 줄)·헤딩·차트 펜스 안은 손대지 않는다. 표 본문 셀은 접는다 —
    독자가 원하는 것은 "한 번 설명, 이후 한글"이고 표 셀도 본문이다.
    """
    seen: set[tuple[str, str]] = set()
    out: list[str] = []
    for text in texts:
        lines = text.split("\n")
        in_chart = False
        prev_was_table = False
        for i, line in enumerate(lines):
            if line.strip().startswith(_CHART_FENCE):
                in_chart = True
            elif in_chart and line.strip().startswith("```"):
                in_chart = False
                continue
            if in_chart:
                continue
            is_table = bool(_TABLE_HEADER_RE.match(line))
            is_table_header = is_table and not prev_was_table
            prev_was_table = is_table
            if _HEADING_RE.match(line) or is_table_header or _TABLE_RULE_RE.match(line):
                # 머리행·헤딩의 쌍도 '본 것'으로 적립한다 — 그 뒤 본문에서 또 병기하지 않게.
                for m in _KO_PAREN_RE.finditer(line):
                    seen.update(_keys(m.group("ko"), m.group("inner")))
                continue

            def _fold(m: re.Match[str]) -> str:
                keys = _keys(m.group("ko"), m.group("inner"))
                if keys & seen:
                    return m.group("ko")
                seen.update(keys)
                return m.group(0)

            lines[i] = _KO_PAREN_RE.sub(_fold, line)
        out.append("\n".join(lines))
    return out


def count_pairs(texts: list[str]) -> int:
    """병기 쌍 수(측정용) — 접기 전후 비교에 쓴다."""
    return sum(len(_KO_PAREN_RE.findall(t)) for t in texts)
