"""주제 → 특허 검색식 후보(CPC 코드 + 국내 검색어).

**LLM이 정하는 것은 검색 조건뿐이고, 수치는 전부 SQL/API가 센다.** 조건이 틀리면
표가 비거나 엉뚱해지지만 없는 수치가 만들어지지는 않는다. 게다가 조건은 설계 브리프
화면과 자료의 방법론 절에 그대로 인쇄되므로 사람이 검증하고 고칠 수 있다 —
검증 가능한 것만 기계에 맡긴다는 원칙 그대로다.

## 왜 두 개를 한 콜에서 받나

- **CPC 코드**: BigQuery는 스캔한 컬럼 크기로 과금된다. 제목 텍스트 매칭은 스캔량이
  커서 예산 게이트에 걸려 대부분 실행되지 않는다. 코드 필터는 스캔량이 작고, 특허
  실무의 정석이기도 하다(a05: "분류별 키워드/분류코드(IPC/CPC) 조합식").
- **국내 검색어**: KIPRIS 자유검색은 여러 단어를 AND로 묶는다. 보고서 제목을 그대로
  넣으면 전멸한다 — 2026-09-06 실측: `수소환원제철` 266건인데 `수소환원제철 기술개발
  동향 분석`은 **0건**, `철강산업 탄소중립 대응 방안 연구`는 10건이었다. 그래서 제목이
  아니라 **핵심 기술 용어**를 따로 뽑아야 한다.

둘 다 같은 판단(이 주제의 기술이 무엇인가)에서 나오므로 한 콜로 받는다.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import structlog

from src.clients.llm.base import CompletionRequest, LLMClient, Message
from src.clients.llm.factory import get_llm_client
from src.core.config import settings

logger = structlog.get_logger(__name__)

DEFAULT_MODEL = settings.term_mining_model  # 실작동 최저가 계보를 따른다
MAX_PREFIXES = 6
_CPC_SUBCLASS = re.compile(r"\b([A-HY]\d{2}[A-Z])\b")

# 국내 검색어의 단어 수 상한. 자유검색이 AND라 3단어부터 급격히 0으로 수렴한다.
MAX_KEYWORD_TOKENS = 2

# 보고서 제목에 붙지만 특허에는 안 나오는 어휘 — 결정적 폴백에서 걷어낸다.
_REPORT_WORDS = frozenset(
    {
        "동향",
        "분석",
        "방안",
        "연구",
        "조사",
        "계획",
        "수립",
        "전략",
        "검토",
        "대응",
        "활성화",
        "추진",
        "사업",
        "과제",
        "보고서",
        "현황",
        "전망",
        "정책",
        "관련",
        "기술개발",
        "개발",
        "및",
        "위한",
        "통한",
        "중심",
        "기반",
        "제고",
        "확대",
    }
)

_SYSTEM = (
    "너는 특허 검색 전문가다. 입력된 보고서 주제에서 특허 검색 조건을 뽑아라.\n"
    "JSON만 출력한다(설명 금지):\n"
    '{"cpc": ["C21B", "..."], "keyword": "...", "keyword_en": "..."}\n'
    f"- cpc: 주제의 핵심 기술에 해당하는 CPC 서브클래스 4자리만(예: C21B, H01M). "
    f"그룹까지 내려가지 말고 최대 {MAX_PREFIXES}개. 넓게 잡으면 무관한 특허가 섞인다.\n"
    "- keyword: 한국 특허 검색용 핵심 기술 용어. **한 단어를 강하게 권한다**"
    f"(최대 {MAX_KEYWORD_TOKENS}단어). 자유검색이 단어를 AND로 묶으므로 '동향·분석·"
    "방안·연구' 같은 보고서 어휘를 넣으면 검색 결과가 0이 된다. "
    "예: '철강산업 탄소중립 대응 방안 연구' → '수소환원제철'\n"
    "- keyword_en: 같은 기술의 **영문 검색어**(해외특허 DB용, 2~4단어). 특허 문헌에서 "
    "쓰이는 표현이어야 한다. 예: '수소환원제철' → 'hydrogen reduction ironmaking'"
)


@dataclass
class PatentSuggestion:
    cpc_prefixes: list[str] = field(default_factory=list)
    keyword: str = ""
    # 해외특허 검색용 영문 용어. KIPRIS 해외 검색은 한글 질의에 0건을 준다(실측).
    keyword_en: str = ""


def parse_cpc_codes(text: str) -> list[str]:
    """텍스트에서 형식이 맞는 CPC 서브클래스만 추출(순서 보존·중복 제거)."""
    out: list[str] = []
    for match in _CPC_SUBCLASS.finditer(text.upper()):
        code = match.group(1)
        if code not in out:
            out.append(code)
    return out[:MAX_PREFIXES]


def normalize_keyword(text: str) -> str:
    """검색어 정규화 — 보고서 어휘를 걷어내고 단어 수를 상한까지 자른다.

    LLM 응답에도 적용한다(지시를 어기고 '수소환원제철 기술 동향'을 줄 수 있다).
    """
    tokens = [t for t in re.split(r"\s+", (text or "").strip()) if t]
    kept = [t for t in tokens if t not in _REPORT_WORDS]
    if not kept:
        kept = tokens
    return " ".join(kept[:MAX_KEYWORD_TOKENS])


def keyword_from_topic(topic: str) -> str:
    """LLM 없이 주제에서 검색어를 뽑는 결정적 폴백.

    보고서 어휘를 걷어내고 남은 것 중 **가장 긴 토큰**을 쓴다 — 한국어 기술 용어는
    합성어라 길수록 구체적이다('수소환원제철' vs '철강').
    """
    tokens = [t for t in re.split(r"[^0-9A-Za-z가-힣]+", topic or "") if t]
    kept = [t for t in tokens if t not in _REPORT_WORDS and len(t) >= 2]
    if not kept:
        return normalize_keyword(topic)
    return max(kept, key=len)


async def suggest_patent_query(
    topic: str, *, model: str = DEFAULT_MODEL, client: LLMClient | None = None
) -> PatentSuggestion:
    """주제 → CPC 후보 + 국내 검색어. 실패해도 검색어는 결정적 폴백으로 채운다."""
    fallback = PatentSuggestion(cpc_prefixes=[], keyword=keyword_from_topic(topic))
    if not topic.strip():
        return PatentSuggestion()
    try:
        response = await (client or get_llm_client()).complete(
            CompletionRequest(
                model=model,
                system=_SYSTEM,
                messages=[Message(role="user", content=topic)],
                max_tokens=200,
            )
        )
    except Exception:
        logger.warning("patents.query.suggest_failed", topic=topic, exc_info=True)
        return fallback

    content = response.content or ""
    keyword = ""
    keyword_en = ""
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group())
            keyword = normalize_keyword(str(data.get("keyword") or ""))
            keyword_en = " ".join(str(data.get("keyword_en") or "").split())[:80]
        except (json.JSONDecodeError, TypeError):
            pass
    suggestion = PatentSuggestion(
        cpc_prefixes=parse_cpc_codes(content),
        keyword=keyword or fallback.keyword,
        keyword_en=keyword_en,
    )
    logger.info(
        "patents.query.suggested",
        topic=topic,
        cpc=suggestion.cpc_prefixes,
        keyword=suggestion.keyword,
        keyword_en=suggestion.keyword_en,
    )
    return suggestion
