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
# 연산자를 쓴 검색식에는 적용하지 않는다(normalize_keyword 참조).
MAX_KEYWORD_TOKENS = 2

# **이 칸은 KIPRIS 검색식을 그대로 받는다.** 2026-09-07 국내·해외 엔드포인트 양쪽에서
# 실측했다 — 담당자가 KIPRIS 화면에서 쓰던 식을 붙여 넣으면 그대로 돈다.
#   `*` AND / `+` OR / `!` NOT / `()` 묶음 / 접미 `*` 절단 / `""` 구문 / `말^2말` 근접
#   `TL=[]` 명칭 / `AB=[]` 초록 / `CL=[]` 청구범위 / `IPC=[]` 분류
#   (같은 기술, 2024년 출원: 자유 266 · `"수소환원제철"` 10 · `TL=[수소환원제철]` 1 ·
#    `TL=[수소환원]*IPC=[C21B]` 2 · 해외 `AB=[hydrogen reduction]*IPC=[C21B]` 121)
# 영문 AND·OR는 연산자가 아니라 **평범한 검색어**로 취급된다(같이 AND로 묶여
# 오히려 건수가 준다: `수소환원제철 OR 전기로` 66건 < `수소환원제철` 266건).
#
# 그래서 IPC 필터에 코드를 새로 배선할 이유가 없다 — 사람이 식에 `IPC=[C21B]`를
# 적으면 그만이다(`cpc_prefixes`가 죽은 필드로 남은 배경).
_OPERATORS = re.compile(r'[*+!()\[\]="^]')

# 검색식 길이 상한. 단어 하나였던 시절의 80자는 검색식을 **문장 중간에서 잘라**
# `...*("semiconductor desig` 같은 깨진 식을 만들었고, KIPRIS는 오류 대신 0건을
# 준다(2026-09-07 실측). 자르는 대신 버리는 쪽이 안전하다 — 아래 _is_balanced 참조.
MAX_EXPRESSION_CHARS = 240


def _is_balanced(expr: str) -> bool:
    """괄호·대괄호·큰따옴표가 맞는지 — 안 맞으면 KIPRIS가 조용히 0건을 준다.

    깨진 식은 실패로 보이지 않는다. 표가 비어 보일 뿐이라 아무도 원인을 못 찾는다.
    대괄호도 센다 — 필드 지정(`TL=[...]`)이 열린 채 끝나면 같은 일이 벌어진다.
    """
    pairs = {"(": ")", "[": "]"}
    stack: list[str] = []
    for ch in expr:
        if ch in pairs:
            stack.append(pairs[ch])
        elif ch in pairs.values():
            if not stack or stack.pop() != ch:
                return False
    return not stack and expr.count('"') % 2 == 0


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
    "연산자: `*`(그리고) `+`(또는) `!`(제외) `()`(묶음), 큰따옴표는 그 말이 붙어 있는 "
    "문헌만. 띄어쓰기는 `*`와 같다. 영문 AND·OR는 연산자가 아니라 평범한 검색어로 "
    "취급되니 쓰지 마라.\n"
    "제목이 아니라 기술을 적어라 - '동향·분석·방안·연구' 같은 보고서 어휘를 넣으면 "
    "결과가 0이 된다.\n"
    "**아래 세 가지는 실측으로 확인된 함정이다(어기면 표가 통째로 못 쓰게 된다).**\n"
    "  (1) `+`로 묶는 가지는 하나하나가 그 기술을 특정해야 한다. 'hydrogen'·'iron'처럼 "
    "흔한 단어를 단독 가지로 두면 백만 건이 잡힌다"
    '(`(hydrogen+H2)*(ironmaking+"direct reduction")` 115만건 vs '
    '`("hydrogen reduction"+"direct reduction")*ironmaking` 218건).\n'
    "  (2) 영문에서 두 단어 이상인 말은 반드시 큰따옴표로 묶어라. 안 묶으면 단어가 "
    "흩어져 있어도 걸린다.\n"
    "  (3) 절단(`단어*`)은 다른 연산자와 섞으면 **결과가 0이 된다**"
    "(`hydrogen*` 171만건이지만 `hydrogen*+H2`는 0건). 절단은 단독으로만 쓰거나 아예 쓰지 마라.\n"
    "- keyword: 한국 특허 검색식. 같은 기술을 부르는 말이 여럿일 때만 `+`로 묶어라. "
    "예: '철강산업 탄소중립 대응 방안 연구' → '(수소환원제철+수소환원)*철강'. "
    f"묶을 말이 하나뿐이면 연산자 없이 기술 용어 {MAX_KEYWORD_TOKENS}단어까지만 적어라.\n"
    "- keyword_en: 같은 기술의 **영문 검색식**(해외특허 DB용). 특허 문헌에서 쓰이는 "
    "표현이어야 한다. 예: '수소환원제철' → "
    '\'("hydrogen reduction"+"direct reduction")*ironmaking\''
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

    **연산자가 보이면 손대지 않는다.** 자르기는 "단어를 나열하면 AND라 3단어부터
    0건"이라는 사정 때문인데, 검색식은 애초에 그 사정을 사람이 직접 다룬 결과다.
    `(수소환원제철+수소환원)*철강`에서 앞 2토큰만 남기면 괄호가 깨진 문자열이
    KIPRIS로 간다(2026-09-07).
    """
    if _OPERATORS.search(text or ""):
        return (text or "").strip()
    tokens = [t for t in re.split(r"\s+", (text or "").strip()) if t]
    kept = [t for t in tokens if t not in _REPORT_WORDS]
    if not kept:
        kept = tokens
    return " ".join(kept[:MAX_KEYWORD_TOKENS])


def _clean_expression(text: str) -> str:
    """LLM이 준 검색식을 다듬는다 — 못 쓸 것은 자르지 말고 버린다.

    깨진 검색식은 KIPRIS에서 **오류가 아니라 0건**으로 돌아온다. 잘린 식을 그대로
    던지면 "그 기술은 특허가 없다"는 거짓 결론이 표로 인쇄된다. 빈 문자열을 주면
    호출부가 결정적 폴백(국문)이나 해외 조회 생략으로 내려간다.
    """
    expr = " ".join((text or "").split())
    if len(expr) > MAX_EXPRESSION_CHARS or not _is_balanced(expr):
        logger.warning("patents.query.expression_rejected", expression=expr[:120])
        return ""
    return normalize_keyword(expr)


def _validate_expression(text: str) -> str:
    """영문 검색식 검증 — 균형·길이만 본다. 단어 수 상한은 걸지 않는다.

    국문 상한(MAX_KEYWORD_TOKENS)은 한국어가 조각으로 AND되는 사정 때문이다. 영문
    자유검색은 `hydrogen reduction ironmaking` 세 단어로 US 307건이 나온다(9/14 실측)
    — 두 단어로 자르면 다른 검색이 된다.
    """
    expr = " ".join((text or "").split())
    if not expr:
        return ""
    if len(expr) > MAX_EXPRESSION_CHARS or not _is_balanced(expr):
        logger.warning("patents.query.expression_rejected", expression=expr[:120])
        return ""
    return expr


_TRANSLATE_SYSTEM = (
    "너는 특허 검색식 번역기다. 입력은 한국 KIPRIS 자유검색 검색식(국문)이고, 출력은 같은 "
    "기술을 미국·유럽·일본·중국 특허 DB(KIPRIS 해외특허, 영문 색인)에서 찾기 위한 "
    "**영문 검색식**이다.\n"
    "규칙:\n"
    "- 연산자·괄호·필드 지정(`*` 그리고, `+` 또는, `!` 제외, `( )`, `말^2말`, `TL=[]` "
    "`AB=[]` `CL=[]` `IPC=[]`)은 구조를 그대로 두고 그 안의 **용어만** 영문으로 바꿔라. "
    "IPC 코드는 그대로 둔다.\n"
    "- 두 단어 이상인 용어는 반드시 큰따옴표로 묶어라. 안 묶으면 단어가 문서 어디에 "
    "흩어져 있어도 걸린다(예: `hydrogen reduction ironmaking` 115만건 vs "
    '`("hydrogen reduction"+"direct reduction")*ironmaking` 218건).\n'
    "- 특허 문헌에서 실제로 쓰이는 표현을 골라라. 같은 기술을 부르는 영문 표현이 여럿이면 "
    "`+`로 묶어라. 절단(`단어*`)은 다른 연산자와 섞으면 0건이 되니 쓰지 마라.\n"
    "- 보고서 어휘(trend, analysis, strategy, study)는 넣지 마라.\n"
    "- 예: '수소환원제철' → '(\"hydrogen reduction\"+\"direct reduction\")*ironmaking', "
    "'특수강' → '\"special steel\"+\"specialty steel\"', "
    "'TL=[수소환원]*IPC=[C21B]' → 'TL=[\"hydrogen reduction\"]*IPC=[C21B]'\n"
    'JSON 한 줄로만 답하라: {"keyword_en": "..."}'
)


async def translate_patent_keyword(
    keyword: str, *, model: str = DEFAULT_MODEL, client: LLMClient | None = None
) -> str:
    """국문 검색식 → 해외 DB용 영문 검색식. 실패·깨진 식은 빈 문자열(해외 조회 생략).

    사람은 국문만 적는다(2026-09-14 결정). 번역이 담당자 의도와 다를 위험은 설계
    브리프가 이 값을 수집 전에 보여 주고 방법론 절에 인쇄하는 것으로 잡는다 — 그래서
    이 함수의 결과는 **어디서 불리든 같은 문자열이어야** 한다(브리프에서 번역해 커밋한
    값을 수집이 그대로 쓴다, workflows/runner._commit_patent_query).
    """
    source = " ".join((keyword or "").split())
    if not source:
        return ""
    try:
        response = await (client or get_llm_client()).complete(
            CompletionRequest(
                model=model,
                system=_TRANSLATE_SYSTEM,
                messages=[Message(role="user", content=source)],
                max_tokens=300,
            )
        )
    except Exception:
        logger.warning("patents.query.translate_failed", keyword=source, exc_info=True)
        return ""
    keyword_en = ""
    match = re.search(r"\{.*\}", response.content or "", re.DOTALL)
    if match:
        try:
            data = json.loads(match.group())
            keyword_en = _validate_expression(str(data.get("keyword_en") or ""))
        except (json.JSONDecodeError, TypeError, AttributeError):
            keyword_en = ""
    if keyword_en:
        logger.info("patents.query.translated", keyword=source, keyword_en=keyword_en)
    else:
        logger.warning("patents.query.translate_empty", keyword=source)
    return keyword_en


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
                # 검색식은 단어 하나보다 길다. 200으로는 JSON이 끊겨 괄호가 안 맞고,
                # 그러면 _clean_expression이 통째로 버려 해외 표가 사라진다(2026-09-07).
                max_tokens=600,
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
            keyword = _clean_expression(str(data.get("keyword") or ""))
            keyword_en = _clean_expression(str(data.get("keyword_en") or ""))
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
