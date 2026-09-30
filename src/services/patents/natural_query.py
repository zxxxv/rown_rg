"""사용자 자연어를 KIPRIS 자유검색식으로 해석한다.

자동 보고서 특허 수집에서 이미 검증된 ``suggest_patent_query``를 재사용한다. 이 계층은
대화형 문장에서 "특허 찾아줘" 같은 요청 표현을 걷어내고, LLM을 쓸 수 없는 로컬/리플레이
환경에서도 최소한의 결정적 KIPRIS 검색식을 만든다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import structlog

from src.clients.llm.base import LLMClient
from src.services.research.patents.cpc import (
    DEFAULT_MODEL,
    keyword_from_topic,
    suggest_patent_query,
)

logger = structlog.get_logger(__name__)

# 검색 의도에는 필요하지만 특허 문헌의 기술어는 아닌 대화 표현.
_REQUEST_WORDS = frozenset(
    {
        "특허",
        "특허들",
        "필요해",
        "필요합니다",
        "필요한",
        "찾아줘",
        "찾아주세요",
        "검색해줘",
        "검색해주세요",
        "알려줘",
        "알려주세요",
        "관련",
        "관한",
        "대한",
        "좀",
        "사용되는",
        "사용된",
        "사용한",
        "활용되는",
        "활용한",
        "이용되는",
        "이용한",
    }
)

# 한국어 조사만 제거한다. 기술 합성어 자체는 건드리지 않는다.
_PARTICLE_SUFFIXES = (
    "으로부터",
    "에서의",
    "에게서",
    "으로",
    "에서",
    "에게",
    "한테",
    "처럼",
    "까지",
    "부터",
    "보다",
    "의",
    "에",
    "을",
    "를",
    "이",
    "가",
    "은",
    "는",
    "와",
    "과",
    "로",
)

_AI_TERMS = frozenset(
    {
        "ai",
        "인공지능",
        "머신러닝",
        "기계학습",
        "딥러닝",
        "artificialintelligence",
    }
)
_AI_EXPRESSION = "(AI+인공지능+머신러닝+딥러닝)"


@dataclass(frozen=True)
class NaturalPatentQuery:
    original_query: str
    normalized_topic: str
    keyword: str
    keyword_en: str
    cpc_prefixes: list[str]
    used_fallback: bool = False


def _strip_particle(token: str) -> str:
    if not token or token.isascii():
        return token
    for suffix in _PARTICLE_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 2:
            return token[: -len(suffix)]
    return token


def normalize_natural_patent_query(text: str) -> str:
    """대화형 요청에서 기술 검색에 불필요한 표현을 제거한다.

    예: ``반도체에 사용되는 AI에 관한 특허가 필요해`` -> ``반도체 AI``.
    """
    tokens = re.findall(r"[0-9A-Za-z가-힣.+#/-]+", text or "")
    cleaned: list[str] = []
    for raw in tokens:
        raw_token = raw.strip()
        if raw_token in _REQUEST_WORDS:
            continue
        token = _strip_particle(raw_token)
        if not token:
            continue
        if token.lower() in {"patent", "patents", "find", "need"}:
            continue
        if token in _REQUEST_WORDS:
            continue
        # 조사 제거 뒤 "특허가" -> "특허"처럼 되는 경우를 한 번 더 거른다.
        if token == "특허":
            continue
        if token not in cleaned:
            cleaned.append(token)
    normalized = " ".join(cleaned).strip()
    return normalized or " ".join((text or "").split())


def _fallback_expression(topic: str) -> str:
    """LLM 없이도 사용할 수 있는 보수적 KIPRIS AND/OR 검색식."""
    tokens = [token for token in topic.split() if token]
    if not tokens:
        return ""

    has_ai = any(token.lower().replace(" ", "") in _AI_TERMS for token in tokens)
    non_ai = [token for token in tokens if token.lower().replace(" ", "") not in _AI_TERMS]
    if has_ai:
        # 주제어를 너무 많이 AND로 묶으면 KIPRIS 결과가 0으로 수렴하므로 핵심 2개까지만.
        core = non_ai[:2]
        return "*".join([*core, _AI_EXPRESSION]) if core else _AI_EXPRESSION

    # 일반 주제도 최대 2개 핵심어만 AND. LLM 실패 시 과도하게 좁히지 않는다.
    return "*".join(tokens[:2])


async def interpret_patent_request(
    text: str,
    *,
    model: str = DEFAULT_MODEL,
    client: LLMClient | None = None,
) -> NaturalPatentQuery:
    """자연어 요청을 KIPRIS 자유검색식으로 변환한다.

    정상 경로는 기존 특허 검색식 제안 LLM을 사용한다. LOCAL/replay에서 캐셋이 없거나
    LLM 호출이 실패하면 대화 표현을 제거한 토큰으로 결정적 검색식을 만든다.
    """
    original = " ".join((text or "").split())
    normalized = normalize_natural_patent_query(original)
    if not normalized:
        return NaturalPatentQuery(
            original_query=original,
            normalized_topic="",
            keyword="",
            keyword_en="",
            cpc_prefixes=[],
            used_fallback=True,
        )

    suggestion = await suggest_patent_query(normalized, model=model, client=client)

    # suggest_patent_query는 LLM 실패 시 keyword_from_topic() 한 단어를 반환한다.
    # 대화형 요청에서는 "반도체 AI" 같은 관계가 사라질 수 있으므로 그 경로만 보강한다.
    llm_fallback_keyword = keyword_from_topic(normalized)
    likely_llm_fallback = (
        not suggestion.cpc_prefixes
        and not suggestion.keyword_en
        and suggestion.keyword == llm_fallback_keyword
    )

    keyword = suggestion.keyword.strip()
    used_fallback = False
    if not keyword or likely_llm_fallback:
        keyword = _fallback_expression(normalized)
        used_fallback = True

    logger.info(
        "patents.natural_query.interpreted",
        original_query=original,
        normalized_topic=normalized,
        keyword=keyword,
        keyword_en=suggestion.keyword_en,
        cpc_prefixes=suggestion.cpc_prefixes,
        used_fallback=used_fallback,
    )
    return NaturalPatentQuery(
        original_query=original,
        normalized_topic=normalized,
        keyword=keyword,
        keyword_en=suggestion.keyword_en,
        cpc_prefixes=suggestion.cpc_prefixes,
        used_fallback=used_fallback,
    )
