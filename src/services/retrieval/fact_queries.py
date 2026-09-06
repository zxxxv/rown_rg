"""핵심 포인트의 수치 사실 → 검색 질의·커버리지 판정(결정적, LLM 없음).

2026-09-06 철강 4장 실사고: 핵심 포인트에 "'50년 고로 7기 전환, 광양 250만톤 전기로
'26.6 가동, CBAM 인증서 75.36유로, 한국 국별쿼터 207.3만톤"이 적혀 있었는데, 수집
단계의 웹 검색 질의는 주제·목차에서만 만들어져 이 수치를 담은 기사(대구일보 2026.3.5
"고로 7기")를 찾지 않았고, 검색 단계의 핵심 포인트 질의는 300자 문단을 통째로 던져
dense 벡터가 흐려졌다. 결과: 목차↔본문 수치 충돌(7기 vs 12기)로 사람 결정 항목이 됐다.

여기서는 핵심 포인트 안의 "수치+단위+앞뒤 낱말"을 사실 단위로 뽑아
(1) 짧은 검색 질의로 만들고(절 검색·웹 검색 공용),
(2) 근거 풀에 그 수치가 실제로 있는지 판정한다(리허설·설계 게이트용 "자료 없음" 목록).

requirements.py가 근거의 **종류**(통계·특허·법령)를 보는 것과 달리, 이 모듈은
**개별 사실**을 본다. 둘은 겹치지 않는다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.core.types import RetrievedChunk, SectionPlan

MAX_FACT_QUERIES = 4  # 절당 사실 질의 상한 — 축·브리프·에이전트 질의를 밀어내지 않게
_LEAD_TOKENS = 4  # 수치 앞에서 끌어오는 낱말 수
_TAIL_TOKENS = 1  # 수치 뒤에서 끌어오는 낱말 수
_MAX_QUERY_CHARS = 48

_UNIT = (
    r"(?:%|％|만\s*톤급?|만톤급?|톤급?|억\s*원|조\s*원|억원|조원|억\s*달러|억달러|만\s*달러|"
    r"유로|달러|불|기|건|개국|개|명|배|톤|t|tCO2|GW|MW|kWh|TWh|㎿|㎾h|분기|호)"
)
_NUM = r"[’']?\d{1,3}(?:,\d{3})*(?:\.\d+)?(?:\s*[~∼]\s*\d{1,3}(?:,\d{3})*(?:\.\d+)?)?"
_FACT_RE = re.compile(rf"(?P<num>{_NUM})\s*(?P<unit>{_UNIT})(?![가-힣A-Za-z])")
# 사실이 아닌 수치 — 연도 표기('26)·출처 마커·조문 번호·근사치.
_APOSTROPHE_YEAR_RE = re.compile(r"^[’']\d{2}")
_SKIP_BEFORE_RE = re.compile(r"(?:출처|근거|제|§|약\s*)$")
_SPLIT_RE = re.compile(r"[,;()（）·—–\-/\[\]]|\s{2,}")
_WS_RE = re.compile(r"\s+")
_LEADING_MARKER_RE = re.compile(r"^(?:\(\s*\d[^)]{0,12}\)|[①-⑳]|\[[^\]]{1,20}\])\s*")


@dataclass(frozen=True)
class Fact:
    number: str  # 원문 표기("207.3", "7", "75.36")
    unit: str  # "만톤", "기", "유로"
    query: str  # 검색 질의("한국 국별쿼터 207.3만톤")
    point_index: int  # 어느 핵심 포인트에서 나왔나

    @property
    def key(self) -> tuple[str, str]:
        return (_norm_number(self.number), _norm_unit(self.unit))


def _norm_number(text: str) -> str:
    return text.replace(",", "").replace("’", "").replace("'", "").replace(" ", "")


def _norm_unit(text: str) -> str:
    return _WS_RE.sub("", text)


def _clean_point(point: str) -> str:
    return _LEADING_MARKER_RE.sub("", " ".join((point or "").split()))


def _is_fact(num: str, before: str) -> bool:
    if _APOSTROPHE_YEAR_RE.match(num):
        return False  # '26.6 같은 연·월 표기
    if _SKIP_BEFORE_RE.search(before):
        return False  # "(출처 12", "제23조", "약 " 뒤의 근사치는 사실 질의로 약하다
    return True


def _phrase(segment: str, start: int, end: int) -> str:
    """수치 앞뒤 낱말을 붙인 짧은 구 — 세그먼트(쉼표·괄호 경계) 안에서만."""
    before = segment[:start].split()
    after = segment[end:].split()
    lead = before[-_LEAD_TOKENS:] if before else []
    tail = after[:_TAIL_TOKENS]
    core = segment[start:end].strip()
    return " ".join([*lead, core, *tail]).strip()[:_MAX_QUERY_CHARS]


def extract_facts(key_points: list[str]) -> list[Fact]:
    """핵심 포인트 목록 → 사실 목록(같은 수치·단위는 한 번만)."""
    out: list[Fact] = []
    seen: set[tuple[str, str]] = set()
    for i, raw in enumerate(key_points or []):
        point = _clean_point(raw)
        if not point:
            continue
        for segment in _SPLIT_RE.split(point):
            segment = segment.strip()
            if not segment:
                continue
            for m in _FACT_RE.finditer(segment):
                num, unit = m.group("num"), m.group("unit")
                if not _is_fact(num, segment[: m.start()]):
                    continue
                fact = Fact(
                    number=num,
                    unit=_norm_unit(unit),
                    query=_phrase(segment, m.start(), m.end()),
                    point_index=i,
                )
                if fact.key in seen:
                    continue
                seen.add(fact.key)
                out.append(fact)
    return out


def _specificity(fact: Fact) -> tuple[int, int]:
    """구체적일수록 앞 — 소수점이 있거나 자릿수가 많은 값이 검색 변별력이 높다."""
    n = _norm_number(fact.number)
    return (1 if "." in n else 0, len(n))


def fact_queries(key_points: list[str], *, limit: int = MAX_FACT_QUERIES) -> list[str]:
    """검색 질의 목록 — 구체 수치(소수·큰 수)를 앞에 두고 상한까지."""
    queries: list[str] = []
    for f in sorted(extract_facts(key_points), key=_specificity, reverse=True):
        if f.query and f.query not in queries:
            queries.append(f.query)
        if len(queries) >= limit:
            break
    return queries


def _chunk_has(chunk_text: str, fact: Fact) -> bool:
    return _norm_number(fact.number) in _norm_number(chunk_text)


def uncovered_facts(section: SectionPlan, chunks: list[RetrievedChunk]) -> list[Fact]:
    """근거 풀에 수치가 한 번도 안 나오는 사실 — 리허설·설계 게이트의 "자료 없음" 목록.

    판정은 보수적이다: 숫자 문자열이 어느 청크에든 있으면 있다고 본다(단위·문맥은 안
    본다). 오탐(있는데 없다고 함)을 줄이는 쪽이다 — 이 목록은 사람에게 보여 주는 경고이지
    차단이 아니다.
    """
    facts = extract_facts(list(section.key_points or []))
    if not facts:
        return []
    texts = [(c.content or "") for c in chunks]
    return [f for f in facts if not any(_chunk_has(t, f) for t in texts)]


def describe_uncovered(facts: list[Fact]) -> str:
    """경고 문장 한 줄 — "핵심 포인트의 수치 3건이 근거 자료에 없음: 고로 7기 전환 · …"."""
    if not facts:
        return ""
    items = " · ".join(f.query for f in facts[:6])
    more = f" 외 {len(facts) - 6}건" if len(facts) > 6 else ""
    return f"핵심 포인트의 수치 {len(facts)}건이 근거 자료에 없음: {items}{more}"
