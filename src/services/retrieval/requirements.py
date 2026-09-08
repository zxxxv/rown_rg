"""자료 요구 명세 — 절이 **어떤 종류의** 근거를 요구하는지, 그게 실제로 걷혔는지.

리허설의 3밴드는 근거 **개수**만 본다(floor 통과 청크 수 ≥ min_chars/750). 그래서
다음이 전부 ok로 통과한다:

- 한 PDF에서 나온 20청크 (철강 4장 실측: 코퍼스의 86%가 자료 1건)
- 2024년 자료만 20청크 (2026 수치 0건)
- 특허 통계가 한 건도 없는 특허분석 절 (철강 4.3: 통계 없는 계획서)

"자료가 있다"와 "그 절이 요구하는 종류의 자료가 있다"는 다른 질문이고, 지금까지는
후자를 아무도 묻지 않았다. 이 모듈이 그 질문을 **결정적으로**(LLM 없이) 던진다.

설계 원칙 셋:

1. **요구 도출도 충족 판정도 코드가 한다.** LLM 판정은 같은 본문에서 44→54로
   요동한 전력이 있다(일관성 그래프 실측). 게이트를 흔드는 신호는 결정적이어야 한다.
2. **감지는 보수적으로.** 오탐(있는데 없다고 함)은 사람을 불필요한 게이트로 부르고,
   미탐(없는데 있다고 함)은 철강 사고를 반복한다. 둘 중에선 오탐이 낫지만, 임계는
   "명백한 공백만 잡는" 쪽으로 뒀다.
3. **판정은 경고까지, 삭제·차단은 안 한다.** 되돌리기 어려운 행위는 사람 몫이다.
"""

from __future__ import annotations

import re
from collections import Counter

from src.core.clock import now
from src.core.types import RetrievedChunk, SectionPlan

# 요구 타입 — 절이 요구할 수 있는 근거의 종류.
TYPE_STAT = "stat"  # 수치·통계
TYPE_RECENT = "recent"  # 최근 연도 수치
TYPE_PATENT = "patent"  # 특허 출원·등록 데이터
TYPE_LAW = "law"  # 법령·제도 원문

TYPE_LABELS: dict[str, str] = {
    TYPE_STAT: "통계·수치",
    TYPE_RECENT: "최근 연도 자료",
    TYPE_PATENT: "특허 데이터",
    TYPE_LAW: "법령·제도 근거",
}


# ── 요구 도출 (절 계획 → 필요한 근거 종류) ────────────────────────────────

# 관점(에이전트) 이름은 프리셋·개인 카탈로그에서 오므로 부분 일치로 본다.
_ANALYST_HINTS: dict[str, tuple[str, ...]] = {
    TYPE_PATENT: ("특허",),
    TYPE_STAT: ("시장", "성과", "경제성", "수요", "재무", "통계", "계량"),
    TYPE_LAW: ("법", "제도", "규제", "정책"),
}

_TEXT_HINTS: dict[str, re.Pattern[str]] = {
    TYPE_PATENT: re.compile(r"특허|지식재산|출원|IPC|CPC|patent", re.I),
    TYPE_STAT: re.compile(
        r"통계|규모|추이|현황|실적|예산|사업비|비용|시장|전망|지표|성과|수요|"
        r"점유율|건수|증가율|매출|투자액|생산량"
    ),
    TYPE_LAW: re.compile(r"법령|법률|규제|제도|시행령|시행규칙|고시|지침|인허가|기준"),
    TYPE_RECENT: re.compile(r"최근|최신|동향|전망|현황"),
}


def _section_text(section: SectionPlan) -> str:
    parts = [section.title or "", section.direction or "", *(section.key_points or [])]
    return " ".join(p for p in parts if p)


def required_types(section: SectionPlan) -> list[str]:
    """절 계획에서 요구 근거 종류를 도출한다(결정적).

    재료는 사람이 목차에서 정한 것뿐이다 — 절 제목·방향·핵심 포인트·배정 관점.
    관점 배정이 가장 강한 신호다: '특허분석'을 배정해 놓고 특허 통계가 없으면 그
    절은 쓸 수 없다는 것이 배정의 의미다.

    recent는 stat이 요구될 때 함께 요구한다 — 수치를 쓰는 절에서 3년 지난 값만
    있는 것은 "자료 있음"이 아니다(검증런 2회 연속 주 감점 축).
    """
    text = _section_text(section)
    analysts = " ".join(section.analysts or [])
    found: list[str] = []
    for type_ in (TYPE_PATENT, TYPE_STAT, TYPE_LAW):
        by_analyst = any(h in analysts for h in _ANALYST_HINTS[type_])
        by_text = bool(_TEXT_HINTS[type_].search(text))
        if by_analyst or by_text:
            found.append(type_)
    if TYPE_STAT in found or _TEXT_HINTS[TYPE_RECENT].search(text):
        found.append(TYPE_RECENT)
    return found


# ── 충족 판정 (근거팩 → 실제로 걷힌 종류) ──────────────────────────────────

# 수치 + 단위. 단위 없는 맨 숫자는 세지 않는다 — 절 번호·목차 번호·전화번호가
# 통계로 둔갑한다(무근거 수치 검출기가 같은 함정에 빠졌던 전력).
_NUMERIC = re.compile(
    r"\d[\d,\.]*\s*(?:%|퍼센트|퍼센트포인트|%p|억원|조원|만원|억|조|만|천|백만|원|달러|USD|EUR|"
    r"톤|t|kg|㎏|GWh|MWh|TWh|kWh|GW|MW|kW|건|명|개사|개|배|년|개월|㎡|km|㎞|ha|bp)"
)
_PATENT_WORDS = re.compile(r"특허|출원|등록건수|IPC|CPC|patent|USPTO|KIPO|WIPO|EPO", re.I)
_LAW_WORDS = re.compile(
    r"제\s*\d+\s*조|법률\s*제\s*\d+|시행령|시행규칙|고시\s*제|「[^」]{2,30}법|"
    r"Regulation\s*\(EU\)|Directive\s*\d{4}/",
)
_YEAR = re.compile(r"(19|20)\d{2}")

# 그 종류가 "있다"고 인정하는 최소 청크 수. 1건이면 우연히 스친 한 문장으로도
# 충족이 되고, 높이면 정상 절이 계속 걸린다.
_MIN_CHUNKS: dict[str, int] = {TYPE_STAT: 3, TYPE_PATENT: 2, TYPE_LAW: 1, TYPE_RECENT: 1}
# '최근'의 기준 — 올해 기준 이 햇수 안쪽. 2를 쓰면 2026년 런에서 2024년 이상.
RECENT_WINDOW_YEARS = 2


def _recent_year_floor() -> int:
    return now().year - RECENT_WINDOW_YEARS


def satisfied_types(chunks: list[RetrievedChunk]) -> list[str]:
    """근거팩에서 실제로 확인되는 근거 종류(결정적 패턴 판정).

    요약 청크(RAPTOR)는 세지 않는다 — 인용 풀에서 빠지므로 본문 근거가 될 수 없다.
    """
    texts = [c.content or "" for c in chunks if not c.is_summary]
    if not texts:
        return []
    floor = _recent_year_floor()
    counts: Counter[str] = Counter()
    for text in texts:
        has_number = bool(_NUMERIC.search(text))
        if has_number:
            counts[TYPE_STAT] += 1
        if has_number and _PATENT_WORDS.search(text):
            counts[TYPE_PATENT] += 1
        if _LAW_WORDS.search(text):
            counts[TYPE_LAW] += 1
        if has_number and any(int(m.group()) >= floor for m in _YEAR.finditer(text)):
            counts[TYPE_RECENT] += 1
    return [t for t, need in _MIN_CHUNKS.items() if counts[t] >= need]


def missing_types(section: SectionPlan, chunks: list[RetrievedChunk]) -> list[str]:
    """이 절이 요구하는데 근거팩에 없는 종류. 빈 목록이면 종류 충족."""
    have = set(satisfied_types(chunks))
    return [t for t in required_types(section) if t not in have]


# ── 편중 실측 (근거팩이 자료 몇 건에 기대는가) ─────────────────────────────

# 한 자료가 절 근거의 이 비율을 넘으면 편중으로 본다. 철강 4장은 86%였고 그
# 상태로 모든 게이트를 통과했다. 0.5는 "절반 이상을 한 자료가 쓴다"는 선이다.
CONCENTRATION_THRESHOLD = 0.5
# 자료가 이보다 적으면 편중을 따지지 않는다 — 업로드 2건짜리 프로젝트에서
# 편중 경고는 사실이지만 조치할 수 없는 잡음이다.
_MIN_CHUNKS_FOR_CONCENTRATION = 6


def concentration(chunks: list[RetrievedChunk]) -> dict[str, object]:
    """근거팩의 자료 편중 실측 → {"share", "n_sources", "top_title", "concentrated"}."""
    citable = [c for c in chunks if not c.is_summary]
    if len(citable) < _MIN_CHUNKS_FOR_CONCENTRATION:
        return {
            "share": 0.0,
            "n_sources": len({c.source_id for c in citable}),
            "concentrated": False,
        }
    counts = Counter(c.source_id for c in citable)
    top_id, top_n = counts.most_common(1)[0]
    share = top_n / len(citable)
    title = next((c.source_title for c in citable if c.source_id == top_id and c.source_title), "")
    return {
        "share": round(share, 2),
        "n_sources": len(counts),
        "top_title": title[:60],
        "concentrated": share > CONCENTRATION_THRESHOLD,
    }


def describe(types_: list[str]) -> str:
    """요구 타입 목록 → 사람이 읽는 한 줄(게이트·로그용)."""
    return ", ".join(TYPE_LABELS.get(t, t) for t in types_)
