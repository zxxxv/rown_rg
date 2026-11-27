"""파이프라인 단계 함수 — research / write / assemble.

- research: 목차 설계(플래너) → 웹 수집 → 청킹·임베딩 인덱싱. SOURCE_POOL 게이트 직전까지.
- write:    섹션별 검색→후보 생성→정적 게이트→자동 채택. run_write_loop 위임 후 곧장 조립.
- assemble: 사람이 고른 후보를 조립하고 보고서 레벨 정적검사(structure_complete) 후 HWPX 렌더.

의존성은 모듈 전역 주입식(_plan_client·_research_service_factory·_web_indexer_factory·
_retriever_factory·_write_client·_exporter) — 테스트는 이를 fake로 교체해 실검색/실LLM/
실DB 없이 파이프라인을 관통시킨다. 실제 LLM 호출은 token_context로 감싸져 토큰이 귀속된다.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from functools import lru_cache, partial
from pathlib import Path
from uuid import UUID

import sentry_sdk
import structlog

from src.clients.llm.base import LLMClient
from src.clients.llm.exceptions import LLMClientError
from src.clients.llm.token_tracker import token_context
from src.clients.parser.base import strip_replacement_chars
from src.core import app_settings
from src.core.clock import now
from src.core.config import settings
from src.core.exceptions import IncompleteReportError
from src.core.sentry_budget import capture_budgeted
from src.core.source_roles import cap_prior_draft, partition_review_memos
from src.core.state import ProjectState
from src.core.types import SectionPlan, SourceRef, SourceType
from src.services.generation.planner import plan_from_outline, plan_sections
from src.services.indexing.raptor import RaptorBuilder, build_raptor_builder
from src.services.indexing.web import (
    StagedWebSource,
    WebSourceIndexer,
    build_web_source_indexer,
)
from src.services.research import (
    ResearchResult,
    ResearchSpec,
    WebResearchService,
    unfired_queries,
)
from src.services.research.web_research import collection_topic
from src.services.retrieval.section import SectionRetriever
from src.workflows import cancel
from src.workflows.events import emit_phase, emit_step
from src.workflows.write_loop import (
    auto_select_survivors,
    check_assembled,
    overlay_working_copy,
    run_write_loop,
)

logger = structlog.get_logger(__name__)

_PREVIEW_MAX_CHARS = 240


# web_fetch가 마크다운 앞에 붙이는 메타 머리말(--- canonical/meta-description ---).
# 미리보기·저장 본문에 남기면 사람 눈과 임베딩 양쪽에 노이즈다.
_WEB_FRONTMATTER_RE = re.compile(r"\A\s*---\s*\n.*?\n\s*---\s*\n?", re.DOTALL)


def strip_web_frontmatter(md: str) -> str:
    """web_fetch 메타 머리말 제거 — 본문이 머리말뿐이면 빈 문자열이 된다."""
    return _WEB_FRONTMATTER_RE.sub("", md, count=1)


_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
# 링크·URL·구두점만으로 이뤄진 줄(내비게이션 메뉴·로고 등) — 본문 문장이 없다.
# 정규식으로 링크 전체를 한 번에 매칭하려 하면 링크 텍스트 안의 대괄호에 걸려 실패한다
# (실측: "[https://twitter.com/intent/tweet?text=...%20[New...]](...)" 형태의 공유 링크가
# 통과해 1,074자짜리 URL 덩어리가 그대로 임베딩됐고, 보고서가 그걸 6번 인용했다).
# 링크와 URL을 먼저 걷어낸 뒤 글자가 남는지 보는 편이 튼튼하다. 링크 텍스트는 최소
# 매칭으로 잡는다 - "](" + URL 이 나올 때까지 밀고 가므로 텍스트 안에 대괄호가 있어도
# 링크 전체를 삼킨다.
_MD_LINK_RE = re.compile(r"\[[^\n]*?\]\([^\s)]*\)")
_URL_RE = re.compile(r"https?://\S+")
_MD_SYNTAX_RE = re.compile(r"[\s>*#|:•·—–×✕✖\-\[\]()!]+")
_WORD_RE = re.compile(r"[A-Za-z0-9가-힣]")


def _is_link_only(line: str) -> bool:
    """링크·URL·마크다운 기호를 걷어낸 뒤 글자가 하나도 안 남으면 본문이 아니다.

    링크 라벨까지 함께 지우는 게 핵심이다 - "[홈](/) [소개](/about)" 같은 메뉴 줄은
    라벨만 남기면 본문처럼 보인다. 반대로 "자세한 내용은 [보고서](url)에서"는 링크를
    걷어내도 문장이 남아 살아남는다.
    """
    rest = _URL_RE.sub(" ", _MD_LINK_RE.sub(" ", line))
    return not _WORD_RE.search(_MD_SYNTAX_RE.sub("", rest))


# 사이트 공통 배너 문구 — 이 마커가 든 줄은 본문이 아니다(정부 누리집 안내 배너,
# JS 렌더 사이트의 메뉴 자리표시자 'Loading…' 등)
_BOILERPLATE_MARKERS = (
    "googletagmanager.com",
    "javascript:void(0)",  # 클릭용 가짜 링크 — 어떤 사이트든 UI 요소
    "대한민국 공식 전자정부 누리집",
    "공식 누리집 주소 확인",
    "아이콘 또는 HTTPS 확인",
    "자물쇠 아이콘과 주소 앞",
    "- Loading…",
    # 한국 사이트 공통 접근성·검색 UI 문구(정부 누리집 헤더 등)
    "화면크기",
    "인기검색어",
    "최근검색어",
    "검색어 자동완성",
    "검색어를 입력",
    "본문 바로가기",
    "주메뉴 바로가기",
)
# 정리 후 이 분량(자)이 안 되면 실본문이 아니라 배너·잔재로 판정 — 검색 근거 불가
_MIN_CONTENT_CHARS = 200


def clean_web_markdown(md: str) -> str:
    """web_fetch 마크다운의 보일러플레이트 제거 — 미리보기·임베딩 오염 방지.

    Anthropic 페처는 페이지 전체를 마크다운으로 주므로 상단 내비게이션·로고 링크·
    추적 스크립트(GTM iframe) 잔재가 본문 앞에 붙는다(2026-08-03 실측). 머리말을
    벗기고, 이미지와 링크만으로 이뤄진 줄을 걷어내 문장이 있는 줄만 남긴다.
    """
    md = strip_replacement_chars(strip_web_frontmatter(md))
    kept: list[str] = []
    for line in md.splitlines():
        if any(marker in line for marker in _BOILERPLATE_MARKERS):
            continue
        no_img = _MD_IMAGE_RE.sub("", line)
        # 빈 줄은 문단 경계로 남긴다 - 청킹이 문단을 보고 자를 수 있어야 본문과
        # 페이지 가구가 한 청크에 안 섞인다.
        if not no_img.strip() or _is_link_only(no_img):
            if kept and kept[-1] != "":
                kept.append("")
            continue
        kept.append(no_img)
    return "\n".join(kept).strip()


# 문단 단위로 껍데기를 지워 임베딩 전에 빼는 안은 **실측 후 폐기했다**(2026-08-12).
# 인용됐던 청크 110개로 검사했더니 12개가 사라졌고, 그중 5개가 진짜 기사 본문이었다 -
# 해외 규제 동향("덴마크·뉴질랜드 규제 논의", "호주 청소년 SNS 470만 계정 폐쇄")과
# 국내 플랫폼 생태계 기사가 "알림/로그인/글자크기 설정" 같은 페이지 가구와 같은 문단
# 덩어리 안에 있었다. 되돌릴 수 없는 제거에서 11% 손실은 받을 수 없다.
#
# 여기 남긴 줄 단위 제거(링크·URL·이미지만 있는 줄)는 판정이 명확하고 손실이 관측된
# 적이 없다. 애매한 것은 색인 뒤 metadata.excluded 표시로 돌린다 - 원본 행이 남아
# 되돌릴 수 있고, 오탐이 나도 원문 대조 화면이 모델이 받은 것을 그대로 보여준다.


def has_usable_content(content_md: str | None) -> bool:
    """본문이 '검색 근거로 쓸 수 있는' 분량인지 판정.

    정부 누리집 배너처럼 회수는 됐지만 실내용이 첨부파일(PDF·HWP)에 있는 페이지는
    정리 후 몇 줄만 남는다(2026-08-03 고용노동부 매뉴얼 실측) — 이런 껍데기를
    '본문 있음'으로 치면 커버리지가 위장되고 사람도 속는다.
    """
    if not content_md:
        return False
    return len(clean_web_markdown(content_md)) >= _MIN_CONTENT_CHARS


# 발췌 키워드에서 뺄 조사·접속류 — 절 제목의 실질 명사만 매칭에 쓴다
_TITLE_STOPWORDS = {"및", "등", "관련", "위한", "대한", "중심", "기반", "그리고", "통한"}
_TOKEN_RE = re.compile(r"[A-Za-z0-9가-힣]{2,}")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _title_keywords(titles: list[str]) -> list[str]:
    kws: list[str] = []
    for t in titles:
        for tok in _TOKEN_RE.findall(t or ""):
            if tok not in _TITLE_STOPWORDS and tok not in kws:
                kws.append(tok)
    return kws


def relevance_excerpt(content_md: str | None, section_titles: list[str] | None) -> str | None:
    """절 제목 키워드가 가장 많이 등장하는 문장 주변 발췌 — 관련성의 눈에 보이는 근거.

    검색 스니펫을 우리 쪽에서 재현하는 장치다: 모델이 본 스니펫은 암호화라 저장이
    안 되므로, 회수한 본문에서 '이 절과 관련인 이유'를 결정적으로 뽑아 보여준다.
    매칭 문장이 없으면 None — 호출부가 본문 앞부분 미리보기로 폴백한다.
    """
    if not content_md or not section_titles:
        return None
    text = " ".join(clean_web_markdown(content_md).split())
    if not text:
        return None
    keywords = _title_keywords(list(section_titles))
    if not keywords:
        return None
    sentences = [s for s in _SENT_SPLIT_RE.split(text) if s.strip()]
    best_i, best_hits = -1, 0
    for i, sent in enumerate(sentences):
        hits = sum(1 for k in keywords if k in sent)
        if hits > best_hits:
            best_i, best_hits = i, hits
    if best_i < 0:
        return None
    excerpt = sentences[best_i]
    j = best_i + 1
    while len(excerpt) < _PREVIEW_MAX_CHARS and j < len(sentences):
        excerpt += " " + sentences[j]
        j += 1
    if len(excerpt) > _PREVIEW_MAX_CHARS:
        excerpt = excerpt[:_PREVIEW_MAX_CHARS].rstrip() + "…"
    return ("…" if best_i > 0 else "") + excerpt


def _source_preview(content_md: str | None) -> str | None:
    """게이트 표시용 본문 미리보기 — 보일러플레이트 제거 후 첫 '문장다운' 줄부터.

    필터를 통과한 짧은 메뉴 잔재("Search Result ×" 류)가 앞머리에 남을 수 있어,
    30자 미만의 짧은 선두 줄들은 건너뛰고 제목/문장부터 미리보기를 시작한다
    (제목 줄 '# …'은 15자 이상이면 인정). 전부 짧으면 앞부분 그대로 폴백.
    """
    if not content_md:
        return None
    lines = [ln.strip() for ln in clean_web_markdown(content_md).splitlines() if ln.strip()]
    if not lines:
        return None
    start = 0
    for i, ln in enumerate(lines):
        if len(ln) >= 30 or (ln.startswith("#") and len(ln) >= 15):
            start = i
            break
    collapsed = " ".join(" ".join(lines[start:]).split())
    if not collapsed:
        return None
    if len(collapsed) <= _PREVIEW_MAX_CHARS:
        return collapsed
    return collapsed[:_PREVIEW_MAX_CHARS].rstrip() + "…"


_ECONOMY_MODEL = "claude-haiku-5-5"
# 절약 모드의 본문 작성 모델 — 4파전 실측(2026-08-08): 절당 $0.039로 Sonnet의 1/5인데
# 인용 분산·개조식 준수는 공동 1위. 대신 서술이 얕아 납품용은 standard를 쓴다.
_ECONOMY_WRITE_MODEL = "gpt-5.4-mini-2026-03-17"
# 파트 소주제 계획 전용 — 문서 구조(분석 틀 축 준수·소제목 위계)를 좌우하는데 절당
# 1콜·600토큰이라 비용이 무시할 수준이라, 절약 모드에서도 상위 모델을 쓴다.
# (Sonnet 5는 같은 역할에서 계획 실패 1/2회 관측해 4.6을 유지했었다. 2026-11-27
# 5.5로 교체 — 계획 실패는 파트 계획 재시도 로그(write_plan)로 지켜본다.)
_PLAN_MODEL = "claude-sonnet-5-5"
# 고급 모드 — 수집은 표준과 같은 Haiku로 환원(2026-08-14 결정, 절감 -$6.5/런).
# 같은 주제 고급/표준 쌍 실측($33.84 분해)에서 Sonnet 수집의 품질 이득이 확인되지
# 않았다: 두 런 모두 20절 완주·분량 동등, Sonnet이 회수 본문을 1.8배 긁었지만 인용
# 기여는 업로드 자료가 지배(고급 런 인용의 77%)라 회수량이 본문 품질로 이어지지
# 않았다. 부실 수집의 하방은 표준과 동일하게 작성 앞의 자료 검토 게이트가 막는다.
# 본문은 모델 품질이 그대로 문장에 남는 구간이라 Opus 유지.
_PREMIUM_RESEARCH_MODEL = "claude-haiku-5-5"
# 목차 설계·pm_verify는 Sonnet 유지 — 런당 콜 수가 적어(설계 1콜·검증 챕터당 1콜)
# 절감 실익이 없고, 구조·판정 품질은 지키는 쪽이 이득.
_PREMIUM_SUPPORT_MODEL = "claude-sonnet-5-5"
# Opus 5 → 5.5(2026-09-26 결정). 같은 근거로 쓴 철강 3절 블라인드 정독에서 5.5가
# 세 절 모두 앞섰다(A Opus 5 low 6.67 / B 5.5 low 7.50 / C 5.5 medium 7.93, 7=납품선).
# Opus 5는 작업 메모 마커("(출처 n 제외)")·10배 표기 불일치·필수 산출물 누락으로
# 3절 중 2절이 납품선 미달. 비용은 medium이 Opus 5 low보다 낮다($8.53 vs $8.93 —
# 캐시 읽기 5%·입력 $4). 대신 시간이 1.6배(3절 26.6→42.8분). 추론 깊이는
# config.write_effort(medium)·write_effort_synthesis(high)가 정한다.
_PREMIUM_WRITE_MODEL = "claude-opus-5-5"
# 고급 모드는 파트 계획도 같은 모델로 쓴다(사용자 결정 2026-08-11). 절당 1콜·수백
# 토큰이라 비용 영향은 미미한데, 파트 소주제 구성이 문서 구조를 그대로 좌우한다.
_PREMIUM_PLAN_MODEL = "claude-opus-5-5"


def _models_for(state: ProjectState) -> dict[str, str]:
    """프로젝트 품질 모드(config.model_mode) → 역할별 모델.

    premium: 수집은 Haiku(표준과 동일), 목차 설계·검증은 Sonnet 4.6, 본문·파트
    계획은 Opus 5(품질 우선). economy: 수집·검증은 Haiku, 본문은 gpt-5.4-mini
    (비용 우선). standard: 전역 설정(DB 오버라이드→env, 기본 Sonnet 4.6).
    economy·standard는 파트 계획만 _PLAN_MODEL. RAPTOR(gemini)·임베딩은 모드와 무관.
    """
    mode = state.options.get("model_mode") if isinstance(state.options, dict) else None
    if mode == "premium":
        return {
            "planner": _PREMIUM_SUPPORT_MODEL,
            "research": _PREMIUM_RESEARCH_MODEL,
            "write": _PREMIUM_WRITE_MODEL,
            "write_plan": _PREMIUM_PLAN_MODEL,
            "verify": _PREMIUM_SUPPORT_MODEL,
        }
    if mode == "economy":
        return {
            "planner": _ECONOMY_MODEL,
            "research": _ECONOMY_MODEL,
            "write": _ECONOMY_WRITE_MODEL,
            "write_plan": _PLAN_MODEL,
            "verify": _ECONOMY_MODEL,
        }
    return {
        "planner": app_settings.get_str("planner_model"),
        "research": app_settings.get_str("research_model"),
        "write": app_settings.get_str("write_model"),
        "write_plan": _PLAN_MODEL,
        "verify": app_settings.get_str("verify_model"),
    }


@lru_cache(maxsize=1)
def _analyst_query_catalog() -> dict[str, list[str]]:
    """에이전트 이름 → 검색 질의 템플릿. 수집 브리프 렌더링용(파일 카탈로그 1회 로드)."""
    from src.prompts import list_analysts

    return {a.name: list(a.queries or []) for a in list_analysts()}


# 절 브리프에 실을 관점 질의 상한 — 다관점 절(최대 5명×2)에서 브리프가 검색어
# 나열로 비대해지지 않게 자른다. 앞 순서 에이전트가 절의 주 관점이다.
_BRIEF_ANALYST_QUERIES_MAX = 6


def _section_brief(sec: SectionPlan) -> str:
    """검색 질의용 절 브리프 — 제목만으론 못 찾는 절(예산·경제성)에 방향·관점을 실어준다.

    장 제목을 함께 싣는다 — 비교형 목차에서는 '개요'·'시사점' 같은 절 제목이 장마다
    반복되므로, 장을 모르면 수집기가 네 장에 같은 검색을 돈다(2026-08-14 실측).
    """
    head = f"{sec.chapter_number}.{sec.section_number} {sec.title}"
    if sec.chapter_title and sec.chapter_title.lower() not in sec.title.lower():
        head += f" ({sec.chapter_title})"
    parts = [head]
    if sec.direction:
        parts.append(sec.direction)
    if sec.key_points:
        parts.append("핵심: " + ", ".join(sec.key_points[:4]))
    if sec.analysts:
        parts.append("관점: " + ", ".join(sec.analysts))
        rendered = analyst_queries_for(sec)
        if rendered:
            parts.append("필수 검색어: " + " / ".join(rendered))
    return " — ".join(parts)


def analyst_queries_for(sec: SectionPlan) -> list[str]:
    """절에 배정된 관점이 요구하는 검색 질의(렌더된 문자열).

    관점의 검색 질의 템플릿을 수집기에 실어 보낸다(2026-08-31 전수 조사) — 이름만
    나열하면 수집기는 그 관점이 요구하는 데이터(특허 출원 통계 등)를 검색할 이유를
    모른다. 철강 실사고: 특허분석 에이전트의 "patent analysis" 질의가 수집·검색
    어디에서도 발화되지 않아 특허 자료가 코퍼스에 0건이었고, 4.3절은 통계 없는
    계획서가 됐다.

    브리프 렌더와 **질의 실행 대장이 같은 목록을 봐야 한다**(2026-09-06) — 프롬프트에
    실은 것과 발화 여부를 대조하는 것이 갈리면 대장이 거짓말을 한다.
    """
    if not sec.analysts:
        return []
    anchor = " ".join(f"{sec.chapter_title} {sec.title}".split())
    rendered: list[str] = []
    for name in sec.analysts:
        for template in _analyst_query_catalog().get(name, [])[:2]:
            if not isinstance(template, str):
                continue
            q = " ".join(template.replace("{topic}", anchor).split())
            if q and q not in rendered:
                rendered.append(q)
    return rendered[:_BRIEF_ANALYST_QUERIES_MAX]


def _search_anchor(state: ProjectState) -> str:
    """검색 계열(장 수집·리랭커·리허설 프로브)의 주제 앵커 — 보고서 제목, 없으면 설명문.

    주제 칸의 역할이 '설명문'으로 바뀌었다(2026-09-06 사용자 결정): AI 실행 계획
    (브리프)·목차 폴백이 읽는 배경 설명이지 검색어가 아니다 — 지시문이 길수록 질의가
    흐려지는 실측(탄소규제 런 383자) 때문. 검색의 범위 울타리는 짧은 보고서 제목이
    맡고, 제목이 빈 옛 프로젝트만 설명문으로 눕는다.
    """
    return state.title.strip() or state.topic


# 한 장의 필수 검색어 상한 — 절마다 관점 질의를 다 합치면 재실행 라운드가
# 검색 예산(research_max_uses)을 통째로 넘긴다. 앞 절이 장의 주 관점이다.
_CHAPTER_REQUIRED_QUERIES_MAX = 8


def _chapter_required_queries(state: ProjectState, section_titles: list[str]) -> list[str]:
    """이 장에서 반드시 발화돼야 하는 검색어 — 절별 관점 질의의 합집합(중복 제거)."""
    wanted = set(section_titles)
    out: list[str] = []
    for sec in state.section_plan:
        if sec.title not in wanted:
            continue
        for q in analyst_queries_for(sec):
            if q not in out:
                out.append(q)
    return out[:_CHAPTER_REQUIRED_QUERIES_MAX]


def _chapter_groups(state: ProjectState) -> list[tuple[int, str, list[str]]]:
    """챕터별 (번호, 제목, 절 제목들) — 분할 수집의 질의 단위.

    챕터 제목은 SectionPlan에 없어 config.outline에서 위치로 가져오고, 없으면
    'N장' 폴백(질의 topic 결합용이라 근사면 충분).

    plan에 chapter_title이 실려 오면 그쪽이 우선이다 — config.outline 폴백은 이 필드가
    없던 시절 게이트 payload에서 복원된 옛 런을 위해 남겨 둔다.
    """
    titles: dict[int, str] = {}
    outline = state.options.get("outline") if isinstance(state.options, dict) else None
    if isinstance(outline, dict):
        for i, ch in enumerate(outline.get("chapters") or [], start=1):
            if isinstance(ch, dict) and isinstance(ch.get("title"), str) and ch["title"].strip():
                titles[i] = ch["title"].strip()
    for s in state.section_plan:
        if s.chapter_title:
            titles[s.chapter_number] = s.chapter_title
    groups: dict[int, list[str]] = {}
    for s in state.section_plan:
        groups.setdefault(s.chapter_number, []).append(s.title)
    return [(n, titles.get(n, f"{n}장"), groups[n]) for n in sorted(groups)]


# 서버 도구 루프가 요청당 PDF 100페이지 상한을 넘겼을 때의 신호. 이 400은 응답이
# 아예 없어 클라이언트가 걷어낼 수 없다 — 회수 횟수를 줄여 다시 부르는 수밖에 없다.
_PDF_PAGE_LIMIT_SIGNAL = "maximum of 100 pdf pages"


# 서버 도구 루프가 쌓아 올린 대화가 모델 입력 상한을 넘겼을 때의 신호. pause_turn
# 재전송은 직전 턴까지를 통째로 다시 보내므로 회수한 페이지 본문이 계속 누적된다 —
# base64 PDF는 재전송에서 걷어내지만(adapters/anthropic._scrub_base64_sources) HTML
# 본문 텍스트는 그대로 쌓인다. 2026-08-19 스모크 실측: 1,136,960 토큰 > 200,000.
_CONTEXT_OVERFLOW_SIGNAL = "prompt is too long"


def _is_pdf_page_limit_error(exc: Exception) -> bool:
    return _PDF_PAGE_LIMIT_SIGNAL in str(exc).lower()


def _is_context_overflow_error(exc: Exception) -> bool:
    return _CONTEXT_OVERFLOW_SIGNAL in str(exc).lower()


async def _collect_chapter_once(
    spec: ResearchSpec,
    *,
    model: str,
    project_id: UUID,
    chapter: int,
    must_fire: list[str] | None = None,
) -> ResearchResult:
    """챕터 1개 수집 1콜 — 회수(web_fetch)가 원인인 400이면 회수 횟수를 1로 줄여 1회 재시도.

    두 가지가 같은 처방을 쓴다:
    - PDF 100페이지 400: 재시도가 없으면 큰 PDF 하나가 챕터를 통째로 0건으로 만든다
      (2026-08-06 실측: 12콜 중 6콜 전멸 → 자료 6건).
    - 입력 상한 초과: 회수한 페이지 본문이 pause_turn 재전송에 누적돼 터진다
      (2026-08-19 스모크: 1,136,960 > 200,000 토큰으로 1장이 통째로 실패, 자료 2건).

    재호출은 요청을 처음부터 새로 만들므로 누적분이 사라지고, 회수를 1회로 줄여
    다시 쌓이지 않게 한다. 재시도는 1회로 캡해 무한성을 유지한다.

    회수 횟수 자체를 낮추는 처방은 이미 실패했다 — 2로 조였더니 HTML 회수가 목 졸려
    자료가 18건에서 9건으로 반토막 났다(config.research_max_fetch_uses 주석).
    """
    service = _research_service_factory()
    try:
        return await service.collect(
            spec,
            model=model,
            max_uses=settings.research_max_uses,
            max_fetch_uses=settings.research_max_fetch_uses,
            max_tokens=settings.research_max_tokens,
            must_fire=must_fire,
        )
    except LLMClientError as exc:
        overflow = _is_context_overflow_error(exc)
        if not (_is_pdf_page_limit_error(exc) or overflow):
            raise
        logger.warning(
            "research.fetch_limit_retry",
            project_id=str(project_id),
            chapter=chapter,
            reason="context_overflow" if overflow else "pdf_page_limit",
            fetch_uses=settings.research_max_fetch_uses,
        )
        return await service.collect(
            spec,
            model=model,
            max_uses=settings.research_max_uses,
            max_fetch_uses=1,
            max_tokens=settings.research_max_tokens,
            must_fire=must_fire,
        )


async def _collect_chapter(
    spec: ResearchSpec,
    *,
    model: str,
    project_id: UUID,
    chapter: int,
) -> ResearchResult:
    """챕터 1개 수집 + **미발화 필수 검색어 재실행 1라운드**(2026-09-06).

    1콜만 돌던 시절에는 필수 검색어를 프롬프트로 부탁하고 끝이었다 - 던졌는지 확인할
    방법도, 안 던졌을 때 손쓸 방법도 없었다. 어댑터가 실제 발화 질의를 대장으로
    남기게 되면서 비로소 "안 던진 것만 다시 던진다"가 가능해졌다.

    재실행은 미발화가 있을 때만 1회 돈다 - 필수 검색어가 없는 장(관점 미배정)이나
    전부 발화된 장은 추가 비용이 0이다. 같은 브리프로 다시 부르지 않고 미발화 목록만
    넘기는 이유는, 같은 입력이면 모델이 같은 질의를 다시 고르기 때문이다.
    """
    first = await _collect_chapter_once(spec, model=model, project_id=project_id, chapter=chapter)
    if not first.missing_queries:
        return first
    logger.warning(
        "research.queries_unfired",
        project_id=str(project_id),
        chapter=chapter,
        n_required=len(spec.required_queries),
        n_fired=len(first.queries),
        missing=first.missing_queries,
    )
    try:
        second = await _collect_chapter_once(
            spec,
            model=model,
            project_id=project_id,
            chapter=chapter,
            must_fire=first.missing_queries,
        )
    except LLMClientError as exc:
        # 재실행 실패가 1차 수집을 버리게 하면 안 된다 - 대장에 미발화로 남기고 간다.
        logger.warning(
            "research.refire_failed", project_id=str(project_id), chapter=chapter, error=str(exc)
        )
        return first

    by_url = {s.url: s for s in first.sources}
    for src in second.sources:
        if src.url not in by_url:
            by_url[src.url] = src
    fired = first.queries + [q for q in second.queries if q not in first.queries]
    still_missing = unfired_queries(spec.required_queries, fired)
    logger.info(
        "research.refire_done",
        project_id=str(project_id),
        chapter=chapter,
        n_new_sources=len(by_url) - len(first.sources),
        still_missing=still_missing,
    )
    return first.model_copy(
        update={
            "sources": list(by_url.values()),
            "queries": fired,
            "missing_queries": still_missing,
        }
    )


def _search_scope(state: ProjectState) -> str:
    """검색 범위(국내/해외/모두) — 프로젝트 옵션에서 온다.

    국내 제도·통계가 본질인 보고서와 해외 기술 동향이 본질인 보고서는 정답이 달라
    한쪽으로 고정할 수 없다(2026-08-11). 값이 없거나 모르면 '모두'(개편 전 기본과
    같은 행동 — 신규 프로젝트는 폼이 항상 값을 쓴다).
    """
    from src.services.research.web_research import DEFAULT_SEARCH_SCOPE, SEARCH_SCOPES

    raw = state.options.get("search_scope") if isinstance(state.options, dict) else None
    return raw if raw in SEARCH_SCOPES else DEFAULT_SEARCH_SCOPE


# 집계 기간(년). 기술성장주기(S-curve)를 보려면 10년은 있어야 한다.
_PATENT_YEARS_BACK = 10


async def _patent_brief(state: ProjectState) -> dict | None:
    """설계 브리프에 실을 특허 집계 계획(수집 전 공개용). 필요 절이 없으면 None.

    검색어의 정본은 목차(SectionPlan.patent_keyword)이고, 비면 절 제목에서 결정적으로
    뽑는다. 화면이 예고한 것과 수집이 던지는 것이 같아야 이 게이트가 장식이 아니다
    (collection_topic의 교훈).

    **영문 검색식 번역이 이 브리프의 유일한 LLM 호출이다**(2026-09-14). 사람은 국문만
    적으므로 해외 조회용 영문 식은 번역해야 하는데, 수집 때 번역하면 사람이 보기 전에
    던져진다. 여기서 번역해 게이트에 보이고, 승인 시 config._patent_query.translations에
    커밋돼 수집이 **같은 문자열**을 쓴다. 이미 커밋된 번역이 있으면 다시 부르지 않는다
    (계획 다시 계산이 비용을 되풀이하지 않게).
    """
    if not settings.patent_connector_enabled or not state.section_plan:
        return None
    from src.services.generation.design_brief import PATENT_DEFAULT_YEARS_BACK, patent_plan
    from src.services.research.patents.cpc import translate_patent_keyword

    saved = _patent_query_from_options(state.options) or {}
    year_to = int(saved.get("year_to") or now().year)
    plan = patent_plan(
        state.section_plan,
        year_from=int(saved.get("year_from") or year_to - PATENT_DEFAULT_YEARS_BACK),
        year_to=year_to,
    )
    if plan is None:
        return None
    translations = _patent_translations(state.options)
    for entry in plan["sections"]:
        if not entry.get("countries"):
            continue  # 해외를 안 고른 절은 번역할 이유가 없다
        keyword = entry["keyword"]
        if keyword not in translations:
            translations[keyword] = await translate_patent_keyword(keyword)
        entry["keyword_en"] = translations[keyword]
    return plan


def _patent_translations(options: dict | None) -> dict[str, str]:
    """커밋된 국문→영문 검색식 번역(config._patent_query.translations). 없으면 빈 dict.

    검색어 정본은 목차다 - 여기 남는 것은 그 검색어의 **파생값**(번역)뿐이라 정본이
    둘이 되지 않는다. 국문이 바뀌면 키가 안 맞아 자연히 다시 번역된다.
    """
    if not isinstance(options, dict):
        return {}
    saved = options.get("_patent_query")
    raw = saved.get("translations") if isinstance(saved, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v.strip()}


def _patent_query_from_options(options: dict | None) -> dict | None:
    """확정된 특허 검색식(config["_patent_query"]) 읽기 — 없으면 None."""
    if not isinstance(options, dict):
        return None
    saved = options.get("_patent_query")
    if not isinstance(saved, dict):
        return None
    out: dict = {}
    # 검색어는 여기 없다 - 정본은 목차(SectionPlan.patent_keyword)다. 프로젝트 단위로
    # 남는 것은 기간뿐이고, CPC·대상국은 BigQuery를 켠 경우에만 의미가 있어 뺐다
    # (2026-09-06 결정: 국내 KIPRIS만으로 특허 절이 성립한다).
    for key in ("year_from", "year_to"):
        try:
            value = int(saved.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value:
            out[key] = value
    return out or None


async def _collect_patent_sources(state: ProjectState) -> list[SourceRef]:
    """특허 데이터가 필요한 **절마다** 집계 자료를 만들어 넣는다.

    웹검색으로는 특허 '기사'만 걸리고 '데이터'는 안 걸린다 - KIPRIS의 검색 결과
    페이지는 JS/POST라 web_fetch로 읽히지 않고, 애초에 필요한 것이 문서가 아니라
    집계 수치(연도별 출원 건수·상위 출원인·IPC 분포)라서 어느 페이지에도 통째로
    존재하지 않는다. 철강 4.3이 '통계 없는 계획서'가 된 구조적 이유다.

    **왜 절 단위인가**(2026-09-06 재판단): 한 보고서가 다루는 기술이 절마다 갈린다
    (예타 4장이 수소환원제철·전기로·CCUS로 나뉘는 식). 프로젝트 단위 자료 하나면
    그중 한 절만 맞는다. 절별로 만들면 각 절의 검색 질의가 자기 자료를 집어가므로
    배분도 낫다 - 하나로 두면 모든 절이 같은 자료를 놓고 경쟁한다.

    **검색어가 같은 절끼리는 자료를 공유한다.** 같은 검색어면 같은 집계가 나오므로
    자료를 두 벌 만들 이유가 없고, KIPRIS 콜(월 1,000회)도 그만큼 아낀다.

    자격증명이 없으면 빈 목록이다 - 커넥터 부재가 수집을 죽이면 안 된다.
    """
    if not settings.patent_connector_enabled or not state.section_plan:
        return []
    from src.services.retrieval.requirements import TYPE_PATENT, required_types

    targets = [s for s in state.section_plan if TYPE_PATENT in required_types(s)]
    if not targets:
        return []

    from src.services.research.patents import ForeignPatentClient, KiprisClient, PatentQuery
    from src.services.research.patents.connector import build_patent_source
    from src.services.research.patents.cpc import keyword_from_topic, translate_patent_keyword

    kipris = KiprisClient()
    foreign = ForeignPatentClient()
    if not kipris.available:
        logger.info(
            "research.patent_connector_unavailable",
            project_id=str(state.project_id),
            reason="KIPRIS 키 없음",
        )
        return []

    topic = _search_anchor(state)
    saved = _patent_query_from_options(state.options) or {}
    year_to = int(saved.get("year_to") or now().year)
    year_from = int(saved.get("year_from") or year_to - _PATENT_YEARS_BACK)
    # 절별 검색어로 묶는다. 사람이 목차에서 적은 값이 1순위, 없으면 절 제목에서,
    # 그것도 비면 보고서 제목에서 결정적으로 뽑는다(전부 비는 일은 없다).
    # 국문·관청 묶음을 키로 한다 - 같은 국문이라도 관청이 다르면 해외 표가 달라진다.
    groups: dict[tuple[str, tuple[str, ...]], list[SectionPlan]] = {}
    for sec in targets:
        keyword = (sec.patent_keyword or "").strip()
        keyword = keyword or keyword_from_topic(sec.title) or keyword_from_topic(topic)
        if keyword:
            groups.setdefault((keyword, tuple(sec.patent_countries)), []).append(sec)
    if not groups:
        return []

    translations = _patent_translations(state.options)
    indexer = await asyncio.to_thread(_web_indexer_factory)
    refs: list[SourceRef] = []
    for (keyword, countries), sections in groups.items():
        labels = [f"{s.chapter_number}.{s.section_number} {s.title}" for s in sections]
        step = f"특허 데이터 집계 · {keyword}"
        emit_step(state.project_id, "research", step, "started")
        # 영문 검색식은 **설계 브리프가 번역해 커밋한 값**이 1순위다 - 게이트가 보여준
        # 식과 수집이 던지는 식이 같아야 한다. 없을 때(게이트 없이 돈 런, 국문이 그새
        # 바뀐 절)만 여기서 번역하고, 그 값도 자료의 방법론 절에 인쇄된다.
        keyword_en = ""
        if countries:
            keyword_en = translations.get(keyword) or await translate_patent_keyword(keyword)
            if not keyword_en:
                logger.warning(
                    "research.patent_en_term_failed",
                    project_id=str(state.project_id),
                    keyword=keyword,
                )
        query = PatentQuery(
            keyword=keyword,
            keyword_en=keyword_en,
            countries=countries,
            year_from=year_from,
            year_to=year_to,
        )
        try:
            collected = await build_patent_source(keyword, query, kipris=kipris, foreign=foreign)
        except Exception:
            # 외부 DB 장애·권한 변경이 수집 전체를 죽이지 않게 격리한다(절 단위).
            logger.warning(
                "research.patent_connector_failed",
                project_id=str(state.project_id),
                keyword=keyword,
                exc_info=True,
            )
            emit_step(state.project_id, "research", step, "failed")
            continue
        if collected is None or not collected.content_md:
            emit_step(state.project_id, "research", step, "failed")
            continue

        source_id = await indexer.stage(
            project_id=state.project_id,
            content_md=collected.content_md,
            url=collected.url,
            title=collected.title,
            reliability=collected.reliability,
            # 이 자료가 어느 절 것인지 박아 둔다 - 자료 게이트의 절별 커버리지와
            # 편중 판정이 이걸 읽는다.
            matched_sections=[s.title for s in sections],
            page_age=str(year_to),
            # 웹 검색이 아니라 API 집계다(0053) - 참고문헌 표기와 화면 구분이 갈린다.
            source_type=SourceType.PATENT.value,
        )
        emit_step(state.project_id, "research", step, "completed")
        logger.info(
            "research.patent_source_added",
            project_id=str(state.project_id),
            keyword=keyword,
            sections=labels,
            n_chars=len(collected.content_md),
        )
        refs.append(
            SourceRef(
                id=source_id,
                source_type=SourceType.PATENT,
                title=collected.title or f"{keyword} 특허 동향 집계",
                url=collected.url,
                reliability=collected.reliability,
                matched_sections=[s.title for s in sections],
                preview=collected.content_md[:300],
                has_content=True,
            )
        )
    return refs


def _record_queries(ledger: dict, chapter: int, result: ResearchResult) -> None:
    """질의 실행 대장에 한 장의 결과를 적립(순서 보존·중복 제거).

    대장은 두 가지를 답한다: "무엇을 검색했나"(fired)와 "요구했는데 끝내 안 던진
    것"(missing). 후자가 비어 있지 않으면 그 장의 관점 데이터는 코퍼스에 없다고
    봐야 한다 — 자료 게이트에서 사람이 볼 수 있어야 하는 사실이다.
    """
    fired: list[str] = ledger.setdefault("fired", [])
    missing: list[str] = ledger.setdefault("missing", [])
    for q in result.queries:
        if q not in fired:
            fired.append(q)
    for q in result.missing_queries:
        if q not in missing:
            missing.append(q)
    ledger.setdefault("by_chapter", {})[str(chapter)] = {
        "fired": list(result.queries),
        "missing": list(result.missing_queries),
        "required": list(result.spec.required_queries),
    }


async def _collect_sources(
    state: ProjectState,
    *,
    exclude_keys: set[str],
    target: int | None = None,
    ensure_coverage: bool = True,
    focus_titles: set[str] | None = None,
    ledger: dict | None = None,
) -> list[SourceRef]:
    """챕터당 1콜 분할 수집 → URL 중복 제거 → 스테이징 → SourceRef 목록.

    보고서당 1콜은 full 보고서에 필요한 자료량(research_min_sources)이 구조적으로
    안 나온다(2026-08-03 실측 2~16건) — 챕터마다 해당 절 제목으로 질의를 좁혀
    수집 폭을 챕터 수 × research_max_uses로 늘린다(무한성 캡 유지).
    exclude_keys는 이미 풀에 있는 출처의 URL 키 — '추가 조사' 보충 라운드가
    기존 출처를 다시 담지 않게 한다.

    target은 이번 호출의 신규 출처 목표치(초기=research_min_sources,
    추가 조사=research_more_batch). ensure_coverage=True(초기 수집)면 1차 패스는
    전 챕터를 돌아 커버리지를 보장하고, 목표 미달 시 보충 패스 1회로 채운다.
    False(추가 조사)면 목표를 채우는 즉시 멈추고, 시작 챕터를 회전시켜 라운드마다
    앞 챕터 자료만 늘어나는 편향을 피한다. 비용 상한 = 챕터 수 × 2콜.

    focus_titles가 있으면 그 절만 질의 대상으로 남긴다(보충 수집을 '자료 0건 절'에
    겨냥). 이미 자료가 넉넉한 절을 다시 검색하면 dedup으로 버려질 결과만 나오고
    빈 절은 계속 빈 채로 남는다 — 실측에서 12,000자 강제 + 재료 없음이 수치 창작의
    직접 원인이었다(2026-08-09). 겨냥할 절이 없으면 전 챕터로 되돌린다.
    """
    pid = state.project_id
    # 첫 호출은 BGE-M3 ONNX 로드(수 초, CPU)다 — 단일 워커 루프에서 그대로 돌리면
    # 그동안 모든 HTTP 응답이 멈춘다(2026-08-15 실측: 승인 직후 화면이 몇 초 '버퍼링').
    # 스레드로 내보내 로드 중에도 API가 살아 있게 한다(이후 호출은 싱글턴이라 즉시).
    indexer = await asyncio.to_thread(_web_indexer_factory)
    refs: list[SourceRef] = []
    seen: set[str] = set(exclude_keys)
    chapters = _chapter_groups(state)
    if focus_titles:
        focused = [(n, t, [x for x in titles if x in focus_titles]) for n, t, titles in chapters]
        focused = [g for g in focused if g[2]]
        if focused:
            chapters = focused
    if not ensure_coverage and chapters:
        offset = len(exclude_keys) % len(chapters)
        chapters = chapters[offset:] + chapters[:offset]
    n_ok = 0
    last_error: Exception | None = None

    def _target_met() -> bool:
        # 목표는 '본문 있는(쓸 수 있는)' 자료 기준 — URL만 있는 껍데기는 세지 않는다
        if target is None:
            return False
        return sum(1 for r in refs if r.has_content) >= target

    for pass_no in (1, 2):
        if pass_no > 1 and (target is None or _target_met()):
            break
        # 보충 성격의 콜(2차 패스 또는 추가 조사 라운드)은 질의를 심화 쪽으로 틀어
        # 같은 검색 결과가 반복 회수(→전부 dedup)되는 낭비를 줄인다.
        supplement = pass_no > 1 or not ensure_coverage
        for ch_num, ch_title, section_titles in chapters:
            if supplement and _target_met():
                break
            label = f"자료 수집 · {ch_num}장 {ch_title}" + (" (보충)" if pass_no > 1 else "")
            emit_step(pid, "research", label, "started")
            spec = ResearchSpec(
                topic=collection_topic(_search_anchor(state), ch_title, supplement=supplement),
                report_type=state.preset or "blank",
                scope=_search_scope(state),
                outline=section_titles,
                briefs=[
                    _section_brief(sec)
                    for sec in state.section_plan
                    if sec.title in set(section_titles)
                ],
                # 보충 패스는 필수 검색어 대조에서 뺀다 - 1차 패스가 이미 던졌는데
                # _collect_chapter는 자기 콜의 발화만 보므로, 넘기면 같은 질의를
                # 매 라운드 다시 던지는 낭비가 된다.
                required_queries=(
                    [] if supplement else _chapter_required_queries(state, section_titles)
                ),
            )
            try:
                with token_context(
                    user_id=state.user_id,
                    project_id=state.project_id,
                    operation=f"research.collect:{ch_num}",
                ):
                    # 벽시계 상한 — 수집은 서버측 검색·회수를 도는 에이전틱 루프라
                    # 응답이 영영 안 오는 상태가 실제로 났다(2026-08-10: 28분 무활동,
                    # 화면은 '수집 중'). 끊고 다음 챕터로 넘어간다.
                    result = await asyncio.wait_for(
                        _collect_chapter(
                            spec,
                            model=_models_for(state)["research"],
                            project_id=state.project_id,
                            chapter=ch_num,
                        ),
                        timeout=settings.research_chapter_timeout_seconds,
                    )
            except TimeoutError as exc:
                emit_step(pid, "research", f"{label} (응답 없음)", "failed")
                # 전 챕터가 타임아웃이면 시스템 문제다 — 아래 n_ok==0 분기가
                # 실행 실패로 승격하도록 원인을 남긴다.
                last_error = LLMClientError(
                    f"{ch_num}장 수집이 {settings.research_chapter_timeout_seconds}초 안에 "
                    "끝나지 않았습니다"
                )
                logger.warning(
                    "research.chapter_timeout",
                    project_id=str(state.project_id),
                    chapter=ch_num,
                    timeout_s=settings.research_chapter_timeout_seconds,
                    error=str(exc),
                )
                continue
            except LLMClientError as exc:
                # 챕터 하나의 실패(재시도 소진·prompt too long 등)가 실행 전체를
                # 죽이지 않게 격리한다 — 해당 챕터만 건너뛰고 나머지를 계속 모아
                # 게이트를 열면, 사람이 '추가 조사'로 빈 챕터를 메울 수 있다.
                emit_step(pid, "research", label, "failed")
                last_error = exc
                logger.warning(
                    "research.chapter_failed",
                    project_id=str(state.project_id),
                    chapter=ch_num,
                    error=str(exc),
                )
                continue
            n_ok += 1
            emit_step(pid, "research", label, "completed")
            if ledger is not None:
                _record_queries(ledger, ch_num, result)
            if result.coverage_gaps:
                logger.warning(
                    "research.coverage_gaps",
                    project_id=str(state.project_id),
                    chapter=ch_num,
                    gaps=result.coverage_gaps,
                )
            for src in result.sources:
                key = source_dedup_key(src.url, src.title)
                if key and key in seen:
                    continue
                if key:
                    seen.add(key)
                content_md = clean_web_markdown(src.content_md or "")
                has_content = has_usable_content(content_md)
                if not has_content:
                    # 본문 없는 출처는 풀에 넣지 않는다 — 검색 근거가 못 되는 껍데기가
                    # 수십 건씩 쌓여 검토를 마비시켰다(2026-08-03 실측 127행 중 ~115
                    # 껍데기). 사이트별 보일러플레이트 필터 추격전도 여기서 끝낸다.
                    continue
                # 출처 저장(원문은 metadata_에). id는 게이트 payload의 SourceRef.id와 일치해야
                # 사람이 제외한 id가 그대로 색인 제외로 이어진다.
                source_id = await indexer.stage(
                    project_id=state.project_id,
                    content_md=content_md,
                    url=src.url,
                    title=src.title,
                    reliability=src.reliability,
                    matched_sections=list(src.matched_sections),
                    page_age=src.page_age,
                )
                # 신호를 SourceRef에 실어 게이트 payload로 — 사람이 취사선택할 근거.
                refs.append(
                    SourceRef(
                        id=source_id,
                        source_type=SourceType.WEB_SEARCH,
                        title=src.title or src.url,
                        url=src.url,
                        reliability=src.reliability,
                        matched_sections=list(src.matched_sections),
                        page_age=src.page_age,
                        preview=relevance_excerpt(content_md, list(src.matched_sections))
                        or _source_preview(content_md),
                        has_content=has_content,
                    )
                )
    if n_ok == 0 and last_error is not None:
        # 성공한 콜이 하나도 없으면 시스템 문제(키·네트워크·전면 한도)일 가능성이
        # 높다 — 빈 게이트를 여는 대신 실행 실패로 승격해 원인이 드러나게 한다.
        raise last_error
    return refs


def source_dedup_key(url: str | None, title: str | None) -> str:
    """출처 중복 판정 키 — URL 우선, 없으면 제목(정규화)."""
    return (url or title or "").strip().lower()


def _with_brief_queries(state: ProjectState, ai_plan: dict | None) -> ProjectState:
    """AI 계획의 절별 search_queries를 section_plan에 병합한다.

    계획이 없거나(콜 실패) 질의가 비면 plan은 그대로다 — 검색은 절 제목·핵심 포인트로
    돌아가고 실행이 막히지 않는다. 게이트에서 사람이 목차를 고쳐 replan하면 이 함수가
    다시 돌아 질의도 새 목차 기준으로 갈린다.
    """
    if not isinstance(ai_plan, dict):
        return state
    by_label = {
        f"{s.get('chapter')}.{s.get('section')}": s.get("search_queries") or []
        for s in (ai_plan.get("sections") or [])
        if isinstance(s, dict)
    }
    if not any(by_label.values()):
        return state
    updated = [
        sec.model_copy(
            update={
                "search_queries": [
                    str(q) for q in by_label.get(f"{sec.chapter_number}.{sec.section_number}", [])
                ]
            }
        )
        for sec in state.section_plan
    ]
    n = sum(len(sec.search_queries) for sec in updated)
    logger.info("brief.section_queries", n_queries=n, n_sections=len(updated))
    return state.with_section_plan(updated)


async def plan_brief(state: ProjectState) -> ProjectState:
    """설계 브리프 단계 — 목차를 실행 계획(section_plan)으로 확정한다. **수집 전**.

    LLM을 쓰지 않는다. 사용자가 확정한 목차를 그대로 옮기고, 브리프가 보여줄 검색
    질의는 검색기와 같은 함수로 계산한다 — 이 게이트가 보여줄 것은 '우리가 실제로 할
    일'이지 그것에 대한 LLM의 서술이 아니다. 화면과 실행이 갈라지면 게이트는 안심시키는
    장식이 된다(services/generation/design_brief 참조).

    진행 이벤트는 'research' 단계의 세부 스텝으로 낸다 — 프론트 phase는 고정 enum이라
    새 이름을 넣으면 메시지 파싱이 깨진다(ws-messages.ts). 게이트 화면 분기는 phase가
    아니라 pending_gate.gate 문자열이 한다.
    """
    pid = state.project_id
    emit_phase(pid, "research", "started")
    emit_step(pid, "research", "설계 브리프 작성", "started")
    if not state.section_plan:
        outline = state.options.get("outline") if isinstance(state.options, dict) else None
        if outline:
            # 사용자가 생성 화면에서 확정한 목차 — LLM 생략, 본 그대로 실행된다.
            state = state.with_section_plan(plan_from_outline(outline))
        else:
            state = state.with_section_plan(
                await plan_sections(
                    state.topic,
                    state.preset or "blank",
                    model=_models_for(state)["planner"],
                    client=_plan_client,
                    user_id=state.user_id,
                    project_id=state.project_id,
                )
            )
    # 분량 목표는 개인 에이전트까지 해석해야 실제 작성과 같은 값이 나온다 — 카탈로그
    # 없이 만들면 개인 에이전트 절이 전부 '목표 없음'으로 보이는 거짓 화면이 된다.
    from src.services.generation.brief_ai import generate_ai_plan
    from src.services.generation.design_brief import build_design_brief

    catalog = await _analyst_catalog(state.user_id, state.options)
    mode = state.options.get("model_mode") if isinstance(state.options, dict) else None
    # 프리셋 도메인 맥락 — 개인 프리셋("u:")·자유 주제는 카탈로그에 없어 빈 값.
    domain_context = ""
    if state.preset:
        try:
            from src.prompts import load_preset

            domain_context = load_preset(state.preset).domain_context
        except KeyError:
            pass
    brief = build_design_brief(
        state.section_plan,
        topic=state.topic,
        catalog=catalog,
        model_mode=mode,
        domain_context=domain_context,
        patent=await _patent_brief(state),
    )
    # 근거팩 겹침 실측(리허설 산출) — 첫 게이트(색인 전)엔 빈 목록, 재개방·재열람부터
    # 실린다. 질의 문자열 중복 경고가 못 보는 '결과 수렴' 재탕의 전조를 사람과
    # AI 계획(소유권 강제)이 함께 본다.
    try:
        from src.services.retrieval.rehearsal import stored_pack_overlaps

        label_by_sid = {
            str(s.section_id): f"{s.chapter_number}.{s.section_number}" for s in state.section_plan
        }
        brief["pack_overlaps"] = await stored_pack_overlaps(state.project_id, label_by_sid)
    except Exception:
        logger.warning("plan_brief.pack_overlaps_failed", project_id=str(pid), exc_info=True)
        brief["pack_overlaps"] = []
    # (업로드 목록 주입은 폐지 — 2026-08-21. 설계 시점의 자료명 배정은 자료 검토에서
    # 제외될 파일을 가리킬 수 있는 유령 배정이었다. 자료명 수준은 코퍼스 확정 후
    # source_canon(정본 배정)이 맡고, 설계 브리프는 구조 수준만 다룬다.)
    # 예상 비용 옆에 '남은 한도'를 같이 보여준다 — 부족해도 **차단하지 않는다**
    # (2026-08-15 사용자 결정: 경고만). 사람이 게이트에서 숫자 두 개를 보고 판단한다.
    from src.clients.llm.quota_gate import remaining_budget

    remaining = await remaining_budget(state.user_id)
    if remaining is not None and isinstance(brief.get("estimate"), dict):
        brief["estimate"]["remaining_limit_usd"] = round(remaining, 1)
    emit_step(pid, "research", "설계 브리프 작성", "completed")
    # AI 실행 계획 — 절별 목표·자료 전략·작성 구성 + 절 간 흐름(LLM 1콜, 제안 전용).
    # 실패해도 게이트는 결정적 브리프만으로 뜬다(계획이 게이트를 막으면 안 된다).
    emit_step(pid, "research", "AI 실행 계획", "started")
    ai_plan = await generate_ai_plan(
        brief,
        model=_models_for(state)["planner"],
        user_id=state.user_id,
        project_id=state.project_id,
        client=_brief_client,
    )
    brief["ai_plan"] = ai_plan
    # 계획이 만든 절별 검색 질의를 plan에 싣는다 — 검색 질의를 사람이 쓰게 하면 대부분
    # 비워 둔다(개인 에이전트 spec.queries가 전부 빈 배열이었던 이유). 기계가 기본값을
    # 만들고 사람은 게이트 화면에서 보고 고친다. plan에 실어야 config._section_plan으로
    # 영속되어 재개·작성까지 같은 질의를 쓴다.
    state = _with_brief_queries(state, ai_plan)
    emit_step(pid, "research", "AI 실행 계획", "completed" if ai_plan else "failed")
    state = state.model_copy(update={"design_brief": brief})
    return state


async def collect(state: ProjectState) -> ProjectState:
    """목차 확인 → 챕터 단위 웹 수집 → 출처 스테이징(원문 저장). SOURCE_POOL 게이트 직전까지.

    목차가 수집 질의(ResearchSpec.outline)의 입력이라 먼저 확정돼야 한다(사람 목차
    필수 정책 — outline이 없으면 레거시 LLM 플래너 폴백). 수집한 출처는
    project_sources에 저장하되 **임베딩은 하지 않는다** — 원문은 metadata_에 담겨
    확정 게이트 너머까지 살아남고, 사람이 채택한 출처만 이후 index 단계에서
    임베딩된다. 본문 없는 출처도 풀에는 남긴다 — 사람이 전체 풀을 보고 판단.
    """
    pid = state.project_id
    emit_phase(pid, "research", "started")
    if not state.section_plan:
        emit_step(pid, "research", "목차 설계", "started")
        outline = state.options.get("outline") if isinstance(state.options, dict) else None
        if outline:
            # 사용자가 생성 화면에서 확정한 목차 — LLM 생략, 본 그대로 실행된다.
            plan = plan_from_outline(outline)
        else:
            plan = await plan_sections(
                state.topic,
                state.preset or "blank",
                model=_models_for(state)["planner"],
                client=_plan_client,
                user_id=state.user_id,
                project_id=state.project_id,
            )
        state = state.with_section_plan(plan)
        emit_step(pid, "research", "목차 설계", "completed")

    # 부분 실패 재시작이면 state.sources에 이전 스테이징 출처가 복원돼 있다(runner).
    # 본문 있는 것만 제외해 중복을 막되, 본문 없는 껍데기는 재회수 기회를 준다
    # (성공 시 stage 업서트로 같은 행이 승격). 부족분 계산도 본문 기준.
    exclude = {
        key for s in state.sources if s.has_content and (key := source_dedup_key(s.url, s.title))
    }
    usable_existing = sum(1 for s in state.sources if s.has_content)
    remaining = max(0, settings.research_min_sources - usable_existing)
    ledger: dict = {}
    refs = await _collect_sources(
        state, exclude_keys=exclude, target=remaining or None, ledger=ledger
    )
    logger.info(
        "research.collected",
        project_id=str(state.project_id),
        n_sources=len(refs),
        n_existing=len(state.sources),
        n_queries_fired=len(ledger.get("fired", [])),
        queries_unfired=ledger.get("missing", []),
    )
    state = state.model_copy(update={"research_ledger": ledger or None})
    # 특허 집계 자료 - 웹검색이 구조적으로 못 찾는 종류라 별도 경로로 넣는다.
    # 실패·미설정은 None이고 수집 결과에 영향이 없다.
    try:
        refs.extend(await _collect_patent_sources(state))
    except Exception:
        logger.warning(
            "research.patent_stage_failed", project_id=str(state.project_id), exc_info=True
        )
    emit_phase(pid, "research", "completed")
    # 재회수 승격분은 기존 껍데기 항목과 id가 같다 — 옛 버전을 걷어내고 병합.
    new_ids = {r.id for r in refs}
    if state.sources and new_ids:
        state = state.model_copy(
            update={"sources": [s for s in state.sources if s.id not in new_ids]}
        )
    return state.add_sources(refs)


async def index(state: ProjectState) -> ProjectState:
    """확정 이후 — 채택된(is_included) 웹 출처만 청킹·임베딩·색인 + RAPTOR.

    확정 게이트에서 사람이 제외한 출처는 is_included=false로 표시돼 load_included에서
    빠지므로 임베딩 자체를 건너뛴다(비용 절감). RAPTOR도 채택분만 요약해 제외 자료가
    요약 트리로 새지 않는다.
    """
    pid = state.project_id
    emit_phase(pid, "indexing", "started")
    emit_step(pid, "indexing", "청킹·임베딩·색인", "started")
    # 파일 소스(업로드·라이브러리) 색인 — 업로드 시점 색인을 유예한 자료(2026-08-20
    # 사용자 결정: 색인 소유자를 런 색인 단계 하나로)와, 어떤 이유로든 청크가 없는
    # 파일 자료를 여기서 파싱·색인한다. 종전엔 이 단계가 웹 본문(content_md)만 알아서
    # 업로드 청크가 사라지면 재색인 경로가 없었다(v5c 1차 사고: 업로드 13건 0청크로
    # 웹만 갖고 진행). 순차 처리 — docling 파싱이 파일당 수 GB를 쓴다(동시 색인 OOM 실측).
    # 단계 계측(2026-09-28): 자료별 단계 시간(index_timing)을 합쳐 '색인이 어디서 느린가'를
    # 한 줄로 남긴다 — 2026-09-18 운영 런의 색인 2시간 39분은 총소요만 있어 되짚지 못했다.
    _t_files = time.perf_counter()
    file_timings = (await _index_pending_file_sources(state.project_id)) or []
    _t_web = time.perf_counter()
    # 모델 첫 로드를 루프 밖으로 — _collect_sources와 같은 이유(단일 워커 API 생존).
    indexer = await asyncio.to_thread(_web_indexer_factory)
    staged, usable, already, indexed, web_timings = await _index_missing_web_sources(
        state.project_id, indexer
    )
    from src.services.indexing.timing import summarize

    logger.info(
        "indexing.stage_summary",
        project_id=str(pid),
        files=len(file_timings),
        files_wall_ms=round((_t_web - _t_files) * 1000, 1),
        files_steps=summarize(file_timings),
        web=len(web_timings),
        web_wall_ms=round((time.perf_counter() - _t_web) * 1000, 1),
        web_steps=summarize(web_timings),
    )
    # 0청크로 끝난 출처(빈 본문·회수 실패 잔재)는 인용될 수 없다 — 채택으로 남기면
    # 전역 인용 번호 자리를 차지해 출처장에 유령 항목이 실린다. 재수집이 본문을
    # 채우면 stage()가 자동 제외를 되돌린다.
    from src.services.indexing.exclusion import auto_exclude_chunkless
    from src.services.retrieval.rehearsal import bump_index_version

    n_excluded = await auto_exclude_chunkless(
        state.project_id, [s.source_id for s in staged if s.source_id not in set(indexed)]
    )
    new_chunks = len(indexed) > len(already & {s.source_id for s in usable})
    if new_chunks or n_excluded:
        # 청크 구성이 변했다 — 리허설 캐시 전체 무효(신규 색인 시 프로젝트 전체 무효 규칙).
        await bump_index_version(state.project_id)
    if not settings.index_span_vectors_inline:
        # 대목 벡터는 검증 화면용 — 색인 안에서 동기로 만들던 4배 물량을 뒤로 뺀다(2026-09-28).
        from src.services.qa.span_vectors import backfill_in_background

        backfill_in_background(state.project_id)
    logger.info(
        "indexing.done",
        project_id=str(state.project_id),
        n_staged=len(staged),
        n_indexed=len(indexed),
    )
    emit_step(pid, "indexing", "청킹·임베딩·색인", "completed")
    if settings.raptor_enabled and indexed and (new_chunks or not await _has_raptor_tree(pid)):
        # 새 청크가 없고 트리도 이미 있으면 재구축하지 않는다 — 재개방 후 재색인이
        # 자료 변화 없이 돌아왔을 때 수백 콜짜리 요약을 다시 사지 않기 위함.
        emit_step(pid, "indexing", "배경 요약 트리(RAPTOR)", "started")
        try:
            n_nodes = await _raptor_builder_factory().build(
                state.project_id,
                depth_mode=state.depth_mode,
                user_id=state.user_id,
                on_progress=lambda msg: emit_step(pid, "indexing", msg, "started"),
            )
            logger.info("raptor.done", project_id=str(state.project_id), n_nodes=n_nodes)
            emit_step(pid, "indexing", "배경 요약 트리(RAPTOR)", "completed")
        except Exception:
            # RAPTOR는 품질 부스터지 필수 경로가 아니다 — 실패해도 파이프라인은 계속 간다.
            logger.warning("raptor.build_failed", project_id=str(state.project_id), exc_info=True)
            # 파이프라인은 계속 간다 — 다만 배경 요약 트리 없이 검색 품질이 내려간다.
            with sentry_sdk.new_scope() as scope:
                scope.set_tag("bg_failure", "raptor_build")
                scope.set_tag("project_id", str(state.project_id))
                sentry_sdk.capture_exception()
            emit_step(pid, "indexing", "배경 요약 트리(RAPTOR)", "failed")
    state = await _rehearser(state)
    emit_phase(pid, "indexing", "completed")
    return state.mark_indexed(indexed)


async def _index_missing_web_sources(
    project_id: UUID, indexer: WebSourceIndexer
) -> tuple[list[StagedWebSource], list[StagedWebSource], set[UUID], list[UUID], list[dict]]:
    """채택된 웹·특허 자료 중 청크 없는 것만 색인한다 — (staged, usable, already, indexed, timings).

    증분 색인 — 이미 청크가 있는 자료는 건너뛴다. index_existing은 무조건 INSERT라
    재실행(크래시 재개·리허설 공백의 자료 게이트 재개방 후 재색인)이 같은 자료를
    두 번 색인하면 청크가 중복돼 검색 결과까지 오염된다. 재수집으로 본문이 바뀐
    자료는 잡지 못하는 한계가 있지만, 중복 오염보다 낫다(본문 교체는 드문 경로).
    """
    staged = await indexer.load_included(project_id)
    already = await _chunked_source_ids(project_id)
    # 색인·RAPTOR는 수 분짜리 단계다 — 자료별/클러스터별 진행을 세부 단계로 발행해
    # 스테퍼가 "멈춘 것처럼" 보이지 않게 한다(2026-08-07 실사용 보고).
    usable = [s for s in staged if has_usable_content(s.content_md)]
    todo = [s for s in usable if s.source_id not in already]
    if len(todo) < len(usable):
        logger.info(
            "indexing.incremental_skip",
            project_id=str(project_id),
            skipped=len(usable) - len(todo),
            total=len(usable),
        )
    indexed: list[UUID] = [s.source_id for s in usable if s.source_id in already]
    timings: list[dict] = []
    # 자료 단위 병렬(2026-09-28). 하나씩 돌리던 직렬은 앱 서버 CPU 임베딩 시절의 메모리
    # 보호였다 — GPU 원격 뒤에는 남는 게 DB 세션과 청킹(토크나이저 락으로 어차피 직렬)뿐.
    # 결과는 todo 순서로 모아 indexed·timings 순서 계약을 지킨다.
    sem = asyncio.Semaphore(max(1, settings.index_web_concurrency))

    async def _one(i: int, src: StagedWebSource):
        async with sem:
            cancel.raise_if_cancelled(project_id)  # 자료 단위 취소 지점(파일 색인 루프와 같은 이유)
            title = f" · {src.title[:24]}" if src.title else ""
            emit_step(project_id, "indexing", f"청킹·임베딩 {i}/{len(todo)}{title}", "started")
            return await indexer.index_existing(
                project_id=project_id,
                source_id=src.source_id,
                # 색인 직전에도 보일러플레이트 정리 — 필터 도입 전에 저장된 행(구데이터)도
                # 임베딩 시점엔 깨끗한 본문을 쓰게 한다.
                content_md=clean_web_markdown(src.content_md),
            )

    results = await asyncio.gather(*(_one(i, src) for i, src in enumerate(todo, start=1)))
    for src, result in zip(todo, results, strict=True):
        if result.chunks_created:
            indexed.append(src.source_id)
        if getattr(result, "timing", None):
            timings.append(result.timing)
    return staged, usable, already, indexed, timings


async def index_missing_sources(project_id: UUID) -> dict[str, int]:
    """본문은 있는데 청크가 없는 채택 자료만 색인한다 — 완료된 보고서에도 쓰는 증분 색인.

    2026-09-16 운영 전수 조사: 8/10~8/12 프로젝트 셋에서 회수된 웹 자료 33건·업로드 2건이
    0청크로 남아 작성기가 본 적이 없었다(당시 색인 크래시 사고의 잔재 — 실패 자료를 다시
    색인하는 경로도, 0청크를 알리는 표시도 없어 그대로 묻혔다). '다시 열기'로도 되지만
    게이트·리허설·재조립까지 다 거치므로, 색인만 채우는 문을 따로 둔다. RAPTOR 트리는
    다시 만들지 않는다(수백 콜) — 새 청크는 리프 검색으로 바로 근거가 된다.
    앱 프로세스 안에서 돌아야 한다(임베딩 모델·설정이 그 안에 있다).

    반환: indexed=새로 청크가 생긴 자료 수, remaining=본문은 있는데 여전히 0청크인 웹 자료 수.
    """
    before = await _chunked_source_ids(project_id)
    await _index_pending_file_sources(project_id)
    indexer = await asyncio.to_thread(_web_indexer_factory)
    _staged, usable, _already, _indexed, _timings = await _index_missing_web_sources(
        project_id, indexer
    )
    after = await _chunked_source_ids(project_id)
    new_ids = after - before
    remaining = [s.source_id for s in usable if s.source_id not in after]
    if new_ids:
        # 청크 구성이 변했다 — 리허설 캐시 무효(런 색인 단계와 같은 규칙).
        from src.services.retrieval.rehearsal import bump_index_version

        await bump_index_version(project_id)
    if new_ids and not settings.index_span_vectors_inline:
        from src.services.qa.span_vectors import backfill_in_background

        backfill_in_background(project_id)
    logger.info(
        "reindex.done",
        project_id=str(project_id),
        n_indexed=len(new_ids),
        n_remaining=len(remaining),
    )
    return {"indexed": len(new_ids), "remaining": len(remaining)}


async def _index_pending_file_sources(project_id: UUID) -> list[dict]:
    """청크 없는 파일 소스(업로드·라이브러리)를 파싱·색인한다 — 런 색인 단계 소유.

    실패는 자료 단위 격리 — 행 메타에 index_error를 남기고 계속 간다. 0청크 잔존분은
    호출부의 auto_exclude_chunkless가 걷어내고, 리허설 공백이면 자료 게이트가 재개방된다.
    """
    from pathlib import Path

    from sqlalchemy import select

    from src.db.models.chunk import Chunk
    from src.db.models.library_node import LibraryNode
    from src.db.models.project_source import ProjectSource
    from src.db.session import async_session_maker
    from src.services.indexing.exclusion import apply_index_outcome
    from src.services.indexing.vector import SourceInput, build_vector_indexing_service

    async with async_session_maker() as session:
        rows = (
            (
                await session.execute(
                    select(ProjectSource).where(
                        ProjectSource.project_id == project_id,
                        # 라이브러리도 받는다 — 실행 전 첨부는 attach 경로가 색인을
                        # "런의 색인 단계로" 미루는데(index_deferred), 이 단계가 업로드만
                        # 보면 그 유예를 아무도 안 받아 채택 자료가 0청크로 남는다
                        # (2026-08-27 철강 런 실사고: 핵심 PDF가 통째로 빠졌다).
                        ProjectSource.source_type.in_(("upload", "library")),
                        ProjectSource.is_included.is_(True),
                        ~ProjectSource.id.in_(
                            select(Chunk.source_id).where(Chunk.project_id == project_id)
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        node_ids = [r.library_node_id for r in rows if r.library_node_id is not None]
        node_paths: dict[UUID, str] = (
            dict(
                (
                    await session.execute(
                        select(LibraryNode.id, LibraryNode.file_path).where(
                            LibraryNode.id.in_(node_ids), LibraryNode.file_path.is_not(None)
                        )
                    )
                ).all()
            )
            if node_ids
            else {}
        )

    def _file_of(r: ProjectSource) -> Path | None:
        raw = r.upload_path if r.source_type == "upload" else node_paths.get(r.library_node_id)
        return Path(raw) if raw else None

    todo = [(r, p) for r in rows if (p := _file_of(r)) is not None and p.is_file()]
    timings: list[dict] = []
    if not todo:
        return
    service = build_vector_indexing_service()
    for i, (row, file_path) in enumerate(todo, start=1):
        # 자료 단위 취소 지점 — 색인 단계에 체크포인트가 없어 취소가 2연속 무시됐다
        # (2026-08-28 v7 실측: cancelling 상태로 4/13→5/13 계속 진행, 백엔드 킬로만
        # 멈춤). 파일 하나가 끝날 때마다 관측한다.
        cancel.raise_if_cancelled(project_id)
        title = (row.title or "파일")[:24]
        emit_step(project_id, "indexing", f"파일 색인 {i}/{len(todo)} · {title}", "started")
        error: str | None = None
        result = None
        try:
            result = await service.index_source(
                SourceInput(
                    project_id=project_id,
                    source_type=row.source_type,
                    file_path=file_path,
                    upload_path=row.upload_path,
                    library_node_id=row.library_node_id,
                    title=row.title,
                )
            )
        except Exception:
            error = "자료를 색인하지 못했습니다. 파일이 손상되지 않았는지 확인해 주세요."
            logger.warning(
                "indexing.file_source_failed",
                project_id=str(project_id),
                title=title,
                exc_info=True,
            )
            # 자료 단위 격리는 그대로 — 행 메타의 index_error로만 보이던 실패를
            # 이벤트로도 올린다. 문서 제목·본문은 싣지 않는다.
            capture_budgeted(
                "index_file_source",
                tags={"project_id": str(project_id)},
                extras={"source_index": f"{i}/{len(todo)}"},
            )
        async with async_session_maker() as session:
            fresh = await session.get(ProjectSource, row.id)
            if fresh is None:
                continue
            meta = dict(fresh.metadata_ or {})
            meta["indexing"] = False
            meta.pop("index_deferred", None)
            if error:
                meta["index_error"] = error
            else:
                meta.pop("index_error", None)
            if result is not None:
                meta["origin"] = fresh.source_type
                meta["chunks"] = result.chunks_created
                if getattr(result, "page_count", None):
                    meta["page_count"] = result.page_count
                if getattr(result, "timing", None):
                    meta["index_timing"] = result.timing
                    timings.append(result.timing)
                if fresh.upload_path and not meta.get("size_bytes"):
                    try:
                        meta["size_bytes"] = Path(fresh.upload_path).stat().st_size
                    except OSError:
                        pass
            fresh.metadata_ = meta
            apply_index_outcome(fresh, int(result.chunks_created) if result else 0)
            await session.commit()
        emit_step(
            project_id,
            "indexing",
            f"파일 색인 {i}/{len(todo)} · {title}",
            "completed" if result is not None else "failed",
        )
    return timings


async def _chunked_source_ids(project_id: UUID) -> set[UUID]:
    """이미 청크가 있는 자료 id — 증분 색인의 스킵 판정용."""
    from sqlalchemy import select

    from src.db.models.chunk import Chunk
    from src.db.session import async_session_maker

    async with async_session_maker() as session:
        rows = (
            await session.execute(
                select(Chunk.source_id)
                .where(Chunk.project_id == project_id, Chunk.track == "content")
                .distinct()
            )
        ).all()
    return {r[0] for r in rows if r[0] is not None}


async def _has_raptor_tree(project_id: UUID) -> bool:
    from sqlalchemy import select

    from src.db.models.raptor_node import RaptorNode
    from src.db.session import async_session_maker

    async with async_session_maker() as session:
        row = (
            await session.execute(
                select(RaptorNode.id).where(RaptorNode.project_id == project_id).limit(1)
            )
        ).scalar_one_or_none()
    return row is not None


async def _design_flows_inbound(project_id: UUID) -> dict[str, int]:
    """AI 실행 계획 flows의 절별 수신 수 — '구성형 절'(앞 절 산출로 쓰는 절) 판정용.

    수신이 많은 절은 검색으로 채우는 절이 아니라 앞 절 결과를 조립하는 절이다 —
    리허설 공백을 자료 부족으로 오진하면 안 된다(builds_on 명시 계약 전까지의 근사).
    flows는 게이트 payload의 AI 원안에서 읽는다(사람 수정본 decision.ai_plan에는
    sections만 실린다).
    """
    from sqlalchemy import select

    from src.db.models.review_point import ReviewPoint
    from src.db.session import async_session_maker

    try:
        async with async_session_maker() as session:
            row = (
                await session.execute(
                    select(ReviewPoint)
                    .where(
                        ReviewPoint.project_id == project_id,
                        ReviewPoint.gate == "design_brief",
                    )
                    .order_by(ReviewPoint.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
    except Exception:
        logger.warning("rehearsal.flows_load_failed", project_id=str(project_id))
        return {}
    ai = (row.payload or {}).get("ai_plan") if row is not None else None
    flows = ai.get("flows") if isinstance(ai, dict) else None
    inbound: dict[str, int] = {}
    for f in flows if isinstance(flows, list) else []:
        if isinstance(f, dict) and f.get("to"):
            to = str(f["to"])
            inbound[to] = inbound.get(to, 0) + 1
    return inbound


# 구성형 절 판정 하한 — flows 수신이 이 수 이상이면 '앞 절 산출로 쓰는 절'로 본다.
_CONSTRUCTIVE_MIN_INFLOWS = 2
# HyDE 남발 경고 비율 — 이 이상이면 부족이 아니라 질의 자체가 문제라는 신호(킬 기준).
_HYDE_OVERUSE_RATIO = 0.75


def _hyde_forced_retriever(state: ProjectState) -> SectionRetriever:
    """HyDE를 강제로 켠 retriever — 리허설 부족 밴드의 재검색 1회용."""
    opts = dict(state.options) if isinstance(state.options, dict) else {}
    opts["hyde_enabled"] = True
    return _retriever_factory(state.model_copy(update={"options": opts}))


def _summary_probe(state: ProjectState):
    """RAPTOR 클러스터 대조용 요약 검색기 — 트리가 꺼져 있으면 None.

    임베딩 클라이언트는 첫 호출 시점에 만든다 — 공백 절이 없는 리허설이 모델 로드를
    사지 않게(색인 경로에서 이미 로드돼 있으면 싱글턴이라 공짜다).
    """
    if not settings.raptor_enabled:
        return None

    async def probe(query: str):
        from src.clients.embedding_factory import get_embedding_client
        from src.db.session import async_session_maker
        from src.services.retrieval._raptor import make_summary_fetcher

        fetch = make_summary_fetcher(
            async_session_maker,
            get_embedding_client(),
            state.project_id,
            top_k=settings.raptor_top_k,
            min_similarity=settings.raptor_min_similarity,
        )
        return await fetch(query)

    return probe


async def rehearse_stale_sections(state: ProjectState) -> list[str]:
    """목차가 바뀐 절만 다시 리허설한다 — 설계 재계산 뒤(목차 저장 직후) 부른다.

    리허설은 첫 실행의 색인 직후에만 돌아, 완주 뒤 목차를 고치면 새 절·바뀐 절의 근거
    충분성을 아무도 재지 않았다(2026-09-16 실측: 알츠하이머 프로젝트 section_rehearsals
    0행 — 리허설 도입 전 프로젝트라 첫 실행에도 없었다). 미반영 카드가 "근거 부족"을
    같이 보여줘야 사람이 쓰기 전에 자료를 더 찾을 수 있다.

    낡음 판정 = 현재 index_version에 이 절의 행이 없거나 plan_hash가 지금 계획과 다름.
    청크가 하나도 없는 프로젝트(첫 실행 전)는 건너뛴다 — 전부 공백으로 떠 소음이다.
    진행 이벤트는 내지 않는다(실행 중인 런이 아니다). 돌린 절 라벨을 돌려준다.
    """
    from src.services.retrieval.rehearsal import (
        current_index_version,
        load_rehearsal_bands,
        plan_fingerprint,
    )

    if not state.section_plan or not await _chunked_source_ids(state.project_id):
        return []
    version = await current_index_version(state.project_id)
    rows = await load_rehearsal_bands(state.project_id, version)
    stale = [
        s
        for s in state.section_plan
        if (row := rows.get(s.section_id)) is None or row.get("plan_hash") != plan_fingerprint(s)
    ]
    if not stale:
        return []
    await _rehearse(state.with_section_plan(stale), quiet=True)
    return [f"{s.chapter_number}.{s.section_number}" for s in stale]


def _no_emit(*_args: object, **_kwargs: object) -> None:
    return None


async def _rehearse(state: ProjectState, *, quiet: bool = False) -> ProjectState:
    """검색 리허설 + 계획 점검 — 색인 직후 자동 단계(게이트 아님).

    quiet=True면 진행 이벤트를 내지 않는다(목차 저장 뒤 낡은 절만 다시 재는 경로 —
    실행 중인 런이 아니라 스테퍼에 단계가 떠서는 안 된다).

    절마다 **작성과 같은 검색**을 한 번 돌려 근거 충분성을 3밴드로 판정한다
    (경계는 절 목표 분량에서 유도 — services/retrieval/rehearsal 참조):

    - ok: 진행. hyde: HyDE 재검색 1회로 보강 시도(더 나은 쪽 채택, 그래도 부족하면
      그대로 진행 — 작성이 scale_for_evidence로 분량을 깎는다).
    - empty: 자료 게이트 재개방 사유. 단 구성형 절(AI 계획 flows 수신이 많은 절)은
      검색으로 못 채우는 절이라 재개방 트리거에서 빼고 경고만 남긴다. RAPTOR
      클러스터에도 유사 요약이 없으면 raptor_gap=True — '질의 문제'가 아니라
      '자료 자체가 없음'이라는 뜻이라 보강 안내가 정확해진다.

    결과 청크는 section_rehearsals에 영속된다 — 작성은 같은 index_version이면 이
    목록을 재검색 없이 그대로 쓴다(리허설↔작성 동근거 계약, make_cached_retriever).

    재개방은 프로젝트당 2회까지(config["_rehearsal_reopens"]) — 그 뒤에도 공백이면
    경고를 남기고 진행한다(절 통합·삭제·성격 재지정은 사람이 취소 후 목차에서 한다).
    """
    from src.services.generation.writer_context import build_writer_context
    from src.services.retrieval.rehearsal import (
        BAND_EMPTY,
        BAND_HYDE,
        attach_shared_sources,
        classify,
        current_index_version,
        empty_floor,
        needed_evidence,
        overlap_pairs_from_packs,
        plan_fingerprint,
        store_rehearsal,
    )
    from src.services.retrieval.requirements import (
        concentration,
        describe,
        missing_types,
        required_types,
    )
    from src.services.retrieval.section import _rerank_query

    pid = state.project_id
    if not state.section_plan:
        return state
    _emit = _no_emit if quiet else emit_step
    version = await current_index_version(pid)
    catalog = await _analyst_catalog(state.user_id, state.options)
    retrieve = _retriever_factory(state)
    hyde_retrieve: SectionRetriever | None = None
    flows_in = await _design_flows_inbound(pid)
    probe = _summary_probe(state)
    sections_report: list[dict] = []
    # 절 라벨 → 근거팩 청크 id — 절쌍 겹침 실측용(질의가 달라도 결과가 수렴하는
    # 재탕 병리는 결과로만 보인다. 2026-09-02 철강 1.1↔5.1 실사고).
    packs: dict[str, set[str]] = {}
    n_total = len(state.section_plan)
    # 절 병렬 리허설(2026-09-28): 절마다 검색·리랭킹이 순차라 10절 7분이었다. 절 사이에
    # 공유 상태가 없어(리허설 행은 절 단위 UPSERT) 세마포어로 겹치고, 보고서·겹침 팩은
    # 결과를 문서 순서로 모아 종전과 같은 순서 계약을 지킨다.
    hyde_lock = asyncio.Lock()
    sem = asyncio.Semaphore(max(1, settings.rehearsal_concurrency))

    async def _one(i: int, section: SectionPlan) -> dict:
        nonlocal hyde_retrieve
        async with sem:
            label = f"{section.chapter_number}.{section.section_number} {section.title}"
            _emit(pid, "indexing", f"검색 리허설 {i}/{n_total} · {label}", "started")
            chunks = await retrieve(section)
            # 작성과 같은 자료 역할 처리 — 의견서는 근거가 아니고 이전 판은 캡한다. 리허설이
            # 이걸 안 하면 "근거 충분"이 이전 판·의견서로 채워진 거짓 안심이 된다.
            chunks, _memos = partition_review_memos(chunks)
            chunks = cap_prior_draft(chunks)
            citable = [c for c in chunks if not c.is_summary]
            # 분량 목표가 없어 기본 창(200~4,000자)으로 떨어진 절은 '목표 없음'으로 본다 —
            # 200자를 목표로 읽으면 근거 1건에도 ok 밴드가 나와 근거 공백 감지가 꺼진다.
            _ctx = build_writer_context(section, catalog)
            needed = needed_evidence(None if _ctx.volume_defaulted else _ctx.min_chars)
            band = classify(len(citable), needed)
            hyde_used = False
            if band == BAND_HYDE:
                async with hyde_lock:
                    if hyde_retrieve is None:
                        hyde_retrieve = _hyde_forced_retriever(state)
                try:
                    second = [c for c in await hyde_retrieve(section) if not c.is_summary]
                except Exception:
                    logger.warning(
                        "rehearsal.hyde_retry_failed", project_id=str(pid), section=label
                    )
                    second = []
                if len(second) > len(citable):
                    citable = second
                    hyde_used = True
                band = classify(len(citable), needed)
            # 구성형 절 판정 — builds_on 명시 계약이 있으면 그게 정식이다(설계 확정:
            # flows 수신 2+는 계약 전까지의 근사였다). 계약이 비어 있으면 근사 유지 —
            # 자유주제·옛 프리셋은 builds_on이 없어 근사가 계속 일해야 한다.
            constructive = bool(section.builds_on) or (
                flows_in.get(f"{section.chapter_number}.{section.section_number}", 0)
                >= _CONSTRUCTIVE_MIN_INFLOWS
            )
            # 종류 판정 - 개수가 충분해도 그 절이 요구하는 **종류**의 근거가 없으면
            # 그 절은 못 쓴다(철강 4.3: 특허 통계 0건인 특허분석 절이 ok로 통과).
            # 결정적 패턴 판정이라 게이트를 흔드는 신호가 요동하지 않는다.
            wanted = required_types(section)
            type_gap = missing_types(section, citable) if band != BAND_EMPTY else wanted
            conc = concentration(citable)
            raptor_gap = False
            if band == BAND_EMPTY and probe is not None:
                try:
                    raptor_gap = not await probe(_rerank_query(section, _search_anchor(state)))
                except Exception:
                    logger.warning("rehearsal.raptor_probe_failed", project_id=str(pid))
            try:
                await store_rehearsal(
                    pid,
                    section.section_id,
                    index_version=version,
                    chunks=citable,
                    band=band,
                    floor_passed=len(citable),
                    needed=needed,
                    hyde_used=hyde_used,
                    warnings={
                        "constructive": constructive,
                        "raptor_gap": raptor_gap,
                        "required_types": wanted,
                        "missing_types": type_gap,
                        "concentration": conc,
                    },
                    plan_hash=plan_fingerprint(section),
                )
            except Exception:
                # 영속 실패 → 작성이 실검색 폴백을 쓴다. 리허설이 색인을 막으면 안 된다.
                logger.warning("rehearsal.store_failed", project_id=str(pid), exc_info=True)
            pack = {str(c.chunk_id) for c in citable if not c.is_summary}
            _emit(pid, "indexing", f"검색 리허설 {i}/{n_total} · {label}", "completed")
            report = {
                "section_id": str(section.section_id),
                "label": label,
                "band": band,
                "floor_passed": len(citable),
                "needed": needed,
                "floor": empty_floor(needed),
                "hyde_used": hyde_used,
                "constructive": constructive,
                "raptor_gap": raptor_gap,
                "required_types": wanted,
                "missing_types": type_gap,
                "concentration": conc,
            }
            if type_gap and band != BAND_EMPTY:
                logger.warning(
                    "rehearsal.type_gap",
                    project_id=str(pid),
                    section=label,
                    missing=describe(type_gap),
                    floor_passed=len(citable),
                )
            if conc.get("concentrated"):
                logger.warning(
                    "rehearsal.concentrated",
                    project_id=str(pid),
                    section=label,
                    share=conc.get("share"),
                    top=conc.get("top_title"),
                )
            return {
                "i": i,
                "section": section,
                "label": label,
                "pack": pack,
                "report": report,
                "hyde_used": hyde_used,
            }

    results = await asyncio.gather(*(_one(i, s) for i, s in enumerate(state.section_plan, start=1)))
    n_hyde = sum(1 for r in results if r["hyde_used"])
    for r in results:
        section = r["section"]
        packs[f"{section.chapter_number}.{section.section_number}"] = r["pack"]
        sections_report.append(r["report"])
    if n_hyde and n_hyde / n_total > _HYDE_OVERUSE_RATIO:
        # 부족 절이 이만큼 많으면 개별 절 보강이 아니라 질의 설계 문제다 — HyDE 킬 기준
        # 판단(20절 중 15절 발동)에 쓰는 신호라 경고로 남긴다.
        logger.warning("rehearsal.hyde_overuse", project_id=str(pid), n_hyde=n_hyde, total=n_total)
    # 절쌍 근거팩 겹침 실측 — 강한 겹침은 재탕의 전조라 경고 로그+보고서로 올린다.
    # 게이트가 다시 열리면 브리프(plan_brief)가 이 실측을 읽어 소유권 분담을 강제한다.
    try:
        pack_overlaps = await attach_shared_sources(overlap_pairs_from_packs(packs))
    except Exception:
        logger.warning("rehearsal.pack_overlap_failed", project_id=str(pid), exc_info=True)
        pack_overlaps = []
    for o in pack_overlaps:
        logger.warning(
            "rehearsal.pack_overlap",
            project_id=str(pid),
            sections=o["sections"],
            jaccard=o["jaccard"],
            shared=o.get("shared_sources"),
        )
    gap_sections = [s for s in sections_report if s["band"] == BAND_EMPTY and not s["constructive"]]
    # 개수는 찼는데 **종류**가 빈 절 - 지금까지 이 상태가 ok로 통과했다.
    # 공백 절(gap_sections)과 같은 재개방 예산 안에서 다룬다: 재개방은 사람에게
    # 자료 보강 기회를 주는 것이고, 예산을 넘으면 경고만 남기고 진행한다.
    type_gap_sections = [
        s
        for s in sections_report
        if s["missing_types"] and not s["constructive"] and s["band"] != BAND_EMPTY
    ]
    concentrated_sections = [s for s in sections_report if s["concentration"].get("concentrated")]
    opts = state.options if isinstance(state.options, dict) else {}
    try:
        reopens = int(opts.get("_rehearsal_reopens") or 0)
    except (TypeError, ValueError):
        reopens = 0
    blocking = bool(gap_sections) or bool(
        type_gap_sections and settings.rehearsal_type_gate_enabled
    )
    reopen = blocking and reopens < 2
    report = {
        "index_version": version,
        "sections": sections_report,
        "pack_overlaps": pack_overlaps,
        "n_hyde": n_hyde,
        "reopen": reopen,
        "reopens_used": reopens,
        # 재개방 예산 소진 후에도 공백 — 경고만 남기고 진행한다(분량은 작성이 깎는다).
        "escalated": blocking and reopens >= 2,
        "type_gap_sections": [
            {"label": s["label"], "missing_types": s["missing_types"]} for s in type_gap_sections
        ],
        "concentrated_sections": [
            {"label": s["label"], **s["concentration"]} for s in concentrated_sections
        ],
    }
    logger.info(
        "rehearsal.done",
        project_id=str(pid),
        bands={
            b: sum(1 for s in sections_report if s["band"] == b) for b in ("ok", "hyde", "empty")
        },
        n_hyde_used=sum(1 for s in sections_report if s["hyde_used"]),
        n_type_gap=len(type_gap_sections),
        n_concentrated=len(concentrated_sections),
        reopen=reopen,
    )
    update: dict = {"rehearsal": report}
    if reopen:
        update["options"] = {**opts, "_rehearsal_reopens": reopens + 1}
        if not state.sources:
            # 재개방 게이트 payload에 자료 풀이 실리도록 채택 자료를 상태로 복원.
            update["sources"] = await _adopted_source_refs(pid)
    return state.model_copy(update=update)


def _ensure_section_plan(state: ProjectState) -> ProjectState:
    """섹션 계획이 없으면 **목차에서 다시 세우고**, 그것도 없을 때만 최소 계획으로 폴백.

    정상 경로는 research의 플래너가 계획을 만들어 config에 남긴다(_section_plan). 그런데
    그 키가 없는 옛 프로젝트가 있다 — 그때 곧장 2절짜리 폴백으로 떨어지면 **저장된 절이
    전부 계획 밖으로 보여** 잔재 청소기가 본문을 통째로 지운다(2026-08-27 실사고: 35절
    보고서가 다시 열기 후 0절이 됐다. 확정 스냅샷이 없었으면 복구도 못 했다).

    config.outline은 사람이 확정한 목차이고 절 안정 id까지 들고 있어, 여기서 세운 계획은
    저장된 행과 id로 그대로 맞는다(실측: 35/35 일치). 폴백은 목차조차 없을 때의 마지막
    안전망으로만 남긴다.
    """
    if state.section_plan:
        return state
    outline = state.options.get("outline") if isinstance(state.options, dict) else None
    if isinstance(outline, dict) and outline.get("chapters"):
        try:
            from src.services.generation.planner import plan_from_outline

            plan = plan_from_outline(outline)
        except ValueError:  # 제목 없는 빈 목차
            plan = []
        if plan:
            logger.info(
                "write.plan_rebuilt_from_outline",
                project_id=str(state.project_id),
                n_sections=len(plan),
            )
            return state.with_section_plan(plan)
    logger.warning("write.plan_fallback", project_id=str(state.project_id))
    plan = [
        SectionPlan(chapter_number=1, section_number=1, title="개요"),
        SectionPlan(chapter_number=2, section_number=1, title="분석"),
    ]
    return state.with_section_plan(plan)


async def _ensure_dependency_graph(state: ProjectState) -> ProjectState:
    """의존 그래프가 비어 있으면 AI가 초안을 뽑아 채운다 — 순서와 이어받기는 한 질문이다.

    작성 루프는 이미 이 그래프로 순서를 정한다(의존 있는 절은 대기, 없는 절끼리 병렬).
    그래서 "어디를 순차로 쓸까"와 "어느 절이 앞 절을 이어받나"를 따로 물을 이유가 없다.
    예전엔 사람이 목차 설계에서 일일이 등록해야 했고, 그래서 사실상 죽은 필드였다
    (예타 프리셋 146절 중 5절, v6 런 주입 적립 0건).

    **지금은 폴백이다**(2026-08-28) — 게이트에서 승인된 브리프 flows가 커밋 시점에
    builds_on으로 이관되므로(runner._commit_design_plan), 여기는 브리프가 실패했거나
    flows가 빈 런에서만 돈다. 사람이 본 흐름과 실행 순서가 갈리지 않게 하기 위함이다.

    **이미 값이 있으면 손대지 않는다** — 프리셋이 손으로 적어 둔 것, 사람이 고친 것,
    flows에서 이관된 것이 정본이다. AI는 빈칸을 메울 뿐이다.

    실패·빈 결과는 그대로 진행한다(종전과 같은 평면 병렬). 여기서 막으면 그래프 하나
    때문에 런이 죽는다.
    """
    plan = list(state.section_plan)
    if not plan or any(s.builds_on for s in plan):
        return state
    from src.services.generation.dependency_graph import draft_builds_on

    emit_step(state.project_id, "writing", "절 의존 그래프", "started")
    graph = await draft_builds_on(
        plan,
        model=_models_for(state)["planner"],
        user_id=state.user_id,
        project_id=state.project_id,
    )
    emit_step(state.project_id, "writing", "절 의존 그래프", "completed")
    if not graph:
        return state
    updated = [
        s.model_copy(update={"builds_on": graph[f"{s.chapter_number}.{s.section_number}"]})
        if f"{s.chapter_number}.{s.section_number}" in graph
        else s
        for s in plan
    ]
    logger.info(
        "write.dependency_graph",
        project_id=str(state.project_id),
        n_linked=len(graph),
        n_sections=len(plan),
    )
    return state.with_section_plan(updated)


def _hyde_enabled_for(state: ProjectState) -> bool:
    """HyDE on/off — 프로젝트 config가 전역 기본값을 오버라이드한다.

    config.hyde_enabled가 있으면 그 값을, 없으면 settings.hyde_enabled(전역 기본).
    model_mode와 같은 프로젝트별 품질 노브 패턴을 따른다.
    """
    opts = state.options if isinstance(state.options, dict) else {}
    return bool(opts.get("hyde_enabled", settings.hyde_enabled))


def _sync_analyst_catalog(state: ProjectState) -> dict:
    """DB 없이 조립하는 에이전트 카탈로그 — 동기 팩토리(_default_retriever_factory)용.

    검색이 배정 에이전트의 질의(AnalystSpec.queries)를 쓰려면 카탈로그가 필요한데,
    팩토리는 동기라 DB를 못 본다. 런 시작 스냅샷(config.analysts)과 파일 카탈로그만으로
    만든다 — 스냅샷이 이미 그 런이 쓸 개인·공유 에이전트를 담고 있어 DB가 필요 없다.
    스냅샷이 없는 옛 런·미리보기는 파일 카탈로그만으로 돌아간다(시스템 질의는 그대로).
    """
    from src.services.prompts import specs_from_snapshot

    frozen = state.options.get("analysts") if isinstance(state.options, dict) else None
    catalog: dict = {}
    for spec in specs_from_snapshot(frozen if isinstance(frozen, list) else []):
        catalog[spec.id] = spec
        catalog[spec.name] = spec
    return catalog


def _default_retriever_factory(state: ProjectState) -> SectionRetriever:
    """실검색 retriever — 프로젝트 인덱스 대상 hybrid 검색에 바인딩.

    lazy import로 모듈 로드를 가볍게 유지(임베딩 모델 로딩 회피). research/index가
    아직 미배선이면 인덱스가 비어 빈 결과가 나올 수 있다(구조는 정상).
    """
    from src.clients.embedding_factory import get_embedding_client
    from src.db.session import async_session_maker
    from src.services.retrieval import HybridSearchClient
    from src.services.retrieval._keyword import KeywordSearchClient
    from src.services.retrieval._semantic import SemanticSearchClient
    from src.services.retrieval.section import make_section_retriever

    embedder = get_embedding_client()
    expander = None
    if _hyde_enabled_for(state):
        from src.services.retrieval._hyde import make_hyde_expander

        expander = make_hyde_expander(
            model=settings.hyde_model, user_id=state.user_id, project_id=state.project_id
        )
    semantic = SemanticSearchClient(async_session_maker, embedder, query_expander=expander)
    keyword = KeywordSearchClient(async_session_maker)
    hybrid = HybridSearchClient(semantic, keyword)

    reranker = None
    if settings.reranker_enabled:
        from src.clients.reranker_factory import get_reranker_client

        reranker = get_reranker_client()

    # 다국어 검색 — 근거 풀에 외국어 자료가 있을 때만 번역 콜을 건다. 국내 자료만 있는
    # 프로젝트가 대다수라 무조건 켜면 절마다 헛콜이 하나씩 붙는다. 판단은 첫 검색
    # 시점에 한 번(여기는 동기 팩토리라 DB를 못 본다).
    translator = None
    if settings.multilingual_search_enabled:
        from src.services.retrieval._multilingual import make_gated_translator

        translator = make_gated_translator(
            async_session_maker,
            state.project_id,
            model=settings.multilingual_query_model,
            min_foreign_ratio=settings.multilingual_min_foreign_ratio,
            user_id=state.user_id,
        )

    summary_fetcher = None
    if settings.raptor_enabled and settings.raptor_write_inject:
        # A/B의 A팔 — 기본 off. 트리 자체는 리허설의 클러스터 대조(_summary_probe)에
        # 계속 쓰이므로 구축은 유지된다. 되돌리기는 raptor_write_inject 하나.
        from src.services.retrieval._raptor import make_summary_fetcher

        summary_fetcher = make_summary_fetcher(
            async_session_maker,
            embedder,
            state.project_id,
            top_k=settings.raptor_top_k,
            min_similarity=settings.raptor_min_similarity,
        )
    return make_section_retriever(
        hybrid,
        state.project_id,
        reranker=reranker,
        summary_fetcher=summary_fetcher,
        translate=translator,
        analyst_catalog=_sync_analyst_catalog(state),
        # 범위 앵커 — 재채점·RAPTOR 검색이 절 제목만으로 표류하지 않게(주제 표류 실측
        # 대응). 설명문(topic)이 아니라 제목이다 — _search_anchor 참조(2026-09-06).
        topic=_search_anchor(state),
        # 절당 근거 공급량 — 분량의 1차 병목 레버(config.retrieval_top_k)
        top_k=settings.retrieval_top_k,
    )


def _default_exporter(
    state: ProjectState, glossary: dict[str, dict[str, str]] | None = None
) -> Path:
    """조립된 보고서를 HWPX로 렌더. lazy import로 hwpx 의존을 사용 시점으로 미룬다."""
    from src.services.export.report import export_report

    return export_report(state, glossary=glossary)


async def _owner_name(user_id: UUID) -> str:
    """표지 작성자 표기용 소유자 이름 — 실행 중엔 필요 없어 렌더 직전에만 읽는다."""
    from src.db.models.user import User
    from src.db.session import async_session_maker

    async with async_session_maker() as session:
        owner = await session.get(User, user_id)
        return owner.name if owner else ""


async def _adopted_source_refs(project_id: UUID) -> list[SourceRef]:
    """채택(is_included) 자료를 출처 최종장용 SourceRef로 로드.

    조립·재개 시점의 state는 프로젝트 행에서 복원돼 sources가 비어 있다 —
    렌더 직전에 DB에서 채택분을 실어줘야 출처장이 생긴다(2026-08-05 실측 수정).
    """
    from sqlalchemy import select

    from src.db.models.project_source import ProjectSource
    from src.db.session import async_session_maker

    async with async_session_maker() as session:
        rows = (
            (
                await session.execute(
                    select(ProjectSource)
                    .where(
                        ProjectSource.project_id == project_id,
                        ProjectSource.is_included.is_(True),
                    )
                    .order_by(ProjectSource.created_at)
                )
            )
            .scalars()
            .all()
        )
    return [
        SourceRef(
            id=r.id,
            source_type=SourceType(r.source_type),
            title=r.title or r.url or "(제목 없음)",
            url=r.url,
            reliability=r.reliability,
            publisher=(r.metadata_ or {}).get("publisher"),
            issue_label=(r.metadata_ or {}).get("issue_label"),
            published_year=(r.metadata_ or {}).get("published_year")
            if isinstance((r.metadata_ or {}).get("published_year"), int)
            else None,
            collected_at=r.created_at,
        )
        for r in rows
    ]


async def _default_section_store(state: ProjectState) -> None:
    """선택 확정된 섹션을 sections 테이블에 영구 저장. lazy import로 DB 의존을 미룬다."""
    from src.services.sections import persist_sections

    await persist_sections(state)


async def _default_draft_store(state: ProjectState, plan, draft) -> None:
    """작성 중 절 초안을 증분 저장(미리보기용). lazy import로 DB 의존을 미룬다."""
    from src.services.sections import persist_draft_section

    await persist_draft_section(state, plan, draft)


async def _default_rule_texts(owner_id, selected: list) -> list[str]:
    """이 보고서에 적용할 작성 규칙 텍스트 — 프로젝트에서 고른 개인 규칙을 반영.

    선택이 없으면 회사 표준 3종 그대로다. 규칙은 절이 아니라 보고서 단위 계약이라
    프로젝트 config.rules에서 한 번 정해 전 절에 같은 규칙이 적용된다.
    """
    from src.db.session import async_session_maker
    from src.services.prompts import resolve_rules

    async with async_session_maker() as session:
        return await resolve_rules(session, owner_id, selected)


async def _default_term_entries(project_id) -> list[dict] | None:
    """색인이 적립한 프로젝트 용어표 — 작성 루프 주입용(generation/term_rules).

    끄여 있거나(설정) 비었거나 로드가 실패하면 None — 용어 없이도 작성은 성립한다.
    """
    if not settings.term_injection:
        return None
    from src.services.generation.term_rules import load_project_terms

    try:
        return await load_project_terms(project_id) or None
    except Exception:
        logger.warning("write.term_load_failed", project_id=str(project_id), exc_info=True)
        return None


async def _default_analyst_catalog(owner_id, options: dict | None = None) -> dict:
    """병합 에이전트 카탈로그(id·name 양쪽 키) — 작성기 주입용.

    작성기는 순수 모듈이라 DB를 못 읽는다. 실행 시작 시 한 번 만들어 넘겨야 사용자가
    만든 개인 에이전트가 실제 작성에 반영된다(그전엔 조용히 무시됐다).

    options(=projects.config)에 런 시작 스냅샷이 있으면 그걸 쓴다 — 남이 공개한
    에이전트는 라이브 참조라 런 도중 주인이 고치거나 내리면 절마다 다른 프롬프트로
    쓰이게 된다(재개하면 더 벌어진다). 없으면(옛 런·미리보기) 지금 값을 읽는다.
    """
    from src.db.session import async_session_maker
    from src.services.prompts import resolve_analysts, specs_from_snapshot

    frozen = (options or {}).get("analysts") if isinstance(options, dict) else None
    if isinstance(frozen, list) and frozen:
        specs = specs_from_snapshot(frozen)
    else:
        async with async_session_maker() as session:
            specs = await resolve_analysts(session, owner_id)
    catalog: dict = {}
    for spec in specs:
        catalog[spec.id] = spec
        catalog[spec.name] = spec
    return catalog


async def _default_chunk_loader(chunk_ids: list) -> list:
    """청크 id → RetrievedChunk. builds_on 주입이 앞 절 확정값의 원 청크를 의존 절
    풀에 덧붙일 때 쓴다 — 인용 사슬이 원 근거로 해소되게(services/ledger 참조)."""
    from sqlalchemy import select as _select

    from src.core.types import RetrievedChunk
    from src.db.models.chunk import Chunk
    from src.db.session import async_session_maker

    if not chunk_ids:
        return []
    async with async_session_maker() as session:
        rows = (
            (await session.execute(_select(Chunk).where(Chunk.id.in_(chunk_ids)))).scalars().all()
        )
    return [
        RetrievedChunk(
            chunk_id=r.id,
            source_id=r.source_id,
            content=r.content,
            score=1.0,  # 주입 청크는 검색 점수가 없다 — 확정값의 근거라 항상 싣는다
        )
        for r in rows
    ]


async def _default_working_copy(project_id) -> dict:
    """sections 행(사람이 고친 작업 사본)을 절 id → (본문, 인용) 으로 읽어온다."""
    import uuid as _uuid

    from sqlalchemy import select

    from src.db.models.section import Section
    from src.db.session import async_session_maker

    async with async_session_maker() as session:
        rows = (
            (await session.execute(select(Section).where(Section.project_id == project_id)))
            .scalars()
            .all()
        )
    # 행 meta도 같이 — 조립이 이 행을 덮어쓸 때 근거 풀·재번호 흔적을 알아야 한다
    # (모르면 이미 전역 번호인 본문을 다시 재번호해 인용을 부순다, 2026-09-08 E5).
    return {
        r.id: (r.content, [_uuid.UUID(str(x)) for x in r.source_ids], dict(r.meta or {}))
        for r in rows
    }


async def _default_sections_cleaner(project_id) -> None:
    """write 시작 시 이전 런 sections 잔재 제거. lazy import로 DB 의존을 미룬다."""
    from src.services.sections import clear_project_sections

    await clear_project_sections(project_id)


async def _default_pm_verifier(state: ProjectState) -> int:
    """PM 검증 리포트 생성·저장(챕터당 1콜). lazy import로 LLM·DB 의존을 미룬다."""
    from src.services.qa.pm_verify import run_pm_verify

    return await run_pm_verify(state, model=_models_for(state)["verify"])


async def _default_retrieval_cacher(
    retrieve: SectionRetriever, state: ProjectState
) -> SectionRetriever:
    """작성 검색에 리허설 캐시를 씌운다 — 리허설↔작성 동근거 계약의 소비자 쪽.

    RAPTOR 주입(A팔)일 때는 캐시를 건너뛴다 — 캐시엔 요약이 없어(인용 불가 배경은
    저장 안 함) 주입 계약이 조용히 깨진다. A팔은 실검색이 곧 계약이다.
    """
    if settings.raptor_enabled and settings.raptor_write_inject:
        return retrieve
    from src.services.retrieval.rehearsal import current_index_version, make_cached_retriever

    return make_cached_retriever(
        retrieve, state.project_id, await current_index_version(state.project_id)
    )


# 주입 지점 — 테스트는 이 전역들을 fake로 교체한다.
_plan_client: LLMClient | None = None
# AI 실행 계획(설계 브리프) 전용 주입 지점 — None이면 brief_ai가 기본 클라이언트 생성.
_brief_client: LLMClient | None = None
_research_service_factory: Callable[[], WebResearchService] = WebResearchService
_web_indexer_factory: Callable[[], WebSourceIndexer] = build_web_source_indexer
_raptor_builder_factory: Callable[[], RaptorBuilder] = build_raptor_builder
_retriever_factory: Callable[[ProjectState], SectionRetriever] = _default_retriever_factory
# 색인 끝 검색 리허설 — 인메모리 척추 테스트는 통과 함수로 교체한다(DB 필요).
_rehearser: Callable[[ProjectState], Awaitable[ProjectState]] = _rehearse
# 작성 검색의 리허설 캐시 래퍼 — 인메모리 테스트는 (r, s) → r 통과로 교체한다.
_retrieval_cacher: Callable[[SectionRetriever, ProjectState], Awaitable[SectionRetriever]] = (
    _default_retrieval_cacher
)
_write_client: LLMClient | None = None
_exporter: Callable[[ProjectState, dict[str, dict[str, str]] | None], Path] = _default_exporter
_section_store: Callable[[ProjectState], Awaitable[None]] = _default_section_store
_draft_store = _default_draft_store
_sections_cleaner = _default_sections_cleaner
_working_copy = _default_working_copy
_analyst_catalog = _default_analyst_catalog
# builds_on 주입용 청크 로더 — 인메모리 척추 테스트는 빈 목록 반환으로 교체한다.
_chunk_loader = _default_chunk_loader


async def _chunk_to_global_for_write(project_id: UUID, chunk_ids: set[UUID]) -> dict[UUID, int]:
    """마커 상속용 청크→전역 자료 번호 — 조립 재번호와 같은 진실을 쓴다."""
    from src.services.sections.renumber import build_chunk_to_global

    return await build_chunk_to_global(project_id, chunk_ids)


_rule_texts = _default_rule_texts
_term_entries = _default_term_entries
_pm_verifier: Callable[[ProjectState], Awaitable[int]] = _default_pm_verifier


def _selected_rule_ids(state: ProjectState) -> list[UUID]:
    """config.rules(개인 작성 규칙 id) 파싱 — 잘못된 값은 조용히 버린다(검증은 생성 시)."""
    raw = state.options.get("rules") if isinstance(state.options, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[UUID] = []
    for x in raw:
        try:
            out.append(UUID(str(x)))
        except (ValueError, TypeError):
            continue
    return out


async def write(state: ProjectState) -> ProjectState:
    """섹션별 후보 생성 + 정적 게이트 + 생존 후보 자동 채택.

    QA 게이트 제거(2026-08-07) — 사람 검토는 완성 후 통합 화면(편집·재작성)에서
    한다. 절이 완성될 때마다 초안을 sections에 증분 저장해(_draft_store) 그 화면이
    작성 중에도 완성분부터 보여준다 — 확정본 전량 교체는 여전히 assemble 몫.
    """
    state = _ensure_section_plan(state)
    state = await _ensure_dependency_graph(state)
    # 정본 배정(2층) — 자료 검토·색인이 끝나 코퍼스가 확정된 지금, 자료명 수준의
    # 서술 담당을 배정해 설계(1층=구조 수준)의 owns/foreign_topics에 병합한다.
    # 설계 시점 배정은 이후 제외될 자료를 가리키는 유령이 될 수 있었다(2026-08-21).
    # 실패는 비치명 — 1층 배정만으로 작성을 계속한다.
    try:
        from src.services.generation.source_canon import refresh_source_canon

        emit_step(state.project_id, "writing", "정본 배정(자료-절 담당)", "started")
        n_canon = await refresh_source_canon(state, model=_models_for(state)["planner"])
        emit_step(state.project_id, "writing", "정본 배정(자료-절 담당)", "completed")
        if n_canon:
            logger.info(
                "write.source_canon", project_id=str(state.project_id), n_assignments=n_canon
            )
    except Exception:
        logger.warning("write.source_canon_failed", project_id=str(state.project_id), exc_info=True)
    # 리허설↔작성 동근거 계약 — 리허설이 영속해 둔 청크 목록을 같은 index_version이면
    # 재검색 없이 그대로 쓴다. 캐시 미스(옛 런·버전 뒤바뀜)는 실검색 폴백.
    retrieve = await _retrieval_cacher(_retriever_factory(state), state)
    emit_phase(state.project_id, "writing", "started")
    # 증분 재개 — 이전 실행이 증분 저장해 둔 완성 절(본문 있는 행)은 건너뛴다.
    # 죽은 런 재개가 완성 절까지 지우고 전부 다시 쓰면 그 비용이 그대로 재청구된다
    # (2026-08-15 실측: 6절 $2어치를 지울 뻔). 건너뛴 절의 행은 assemble의
    # overlay_working_copy가 합성 후보로 승격해 조립에 포함시킨다(기존 계약 재사용).
    working = await _working_copy(state.project_id)
    plan_ids = {s.section_id for s in state.section_plan}
    done_ids = {sid for sid, row in working.items() if sid in plan_ids and row[0].strip()}
    # 본문이 있는데 계획 밖으로 보이는 행 — 절 안정 id(0043) 이전 데이터이거나 계획이
    # 어긋난 경우다. 이걸 그냥 두면 아래 청소기가 **멀쩡한 본문을 지운다**(2026-08-27
    # 실사고: 35절이 0절이 됐다). 계획과 위치가 겹치면 완성으로 쳐 건너뛴다 —
    # 미반영 판정이 같은 이유로 위치 폴백을 쓰는 것과 같은 판단이다.
    orphans = {sid for sid, row in working.items() if sid not in plan_ids and row[0].strip()}
    if orphans:
        logger.warning(
            "write.orphan_sections",
            project_id=str(state.project_id),
            n_orphans=len(orphans),
            n_plan=len(plan_ids),
        )
    kept_meta: dict[UUID, dict] = {}
    if done_ids:
        logger.info(
            "write.incremental_resume",
            project_id=str(state.project_id),
            skipped=len(done_ids),
            total=len(state.section_plan),
        )
        # 보존 절의 지표(근거 추적·자료부족 배지)도 행에서 되살린다 — 안 하면 조립의
        # 전량 교체가 그 절들의 meta를 빈 값으로 덮는다.
        from sqlalchemy import select as _select

        from src.db.models.section import Section as _Section
        from src.db.session import async_session_maker as _asm

        async with _asm() as _session:
            rows = (
                (await _session.execute(_select(_Section).where(_Section.id.in_(done_ids))))
                .scalars()
                .all()
            )
        kept_meta = {r.id: dict(r.meta or {}) for r in rows}
    elif orphans:
        # 본문 있는 행이 남아 있는데 계획과 id가 안 맞는다 — 지우면 사람이 손댄 결과가
        # 사라진다. 잔재 청소는 "쓸 게 아무것도 없을 때"만 안전하다.
        logger.warning(
            "write.cleaner_skipped_for_orphans",
            project_id=str(state.project_id),
            n_orphans=len(orphans),
        )
    else:
        await _sections_cleaner(state.project_id)  # 이전 런 잔재 제거(증분 초안과 혼재 방지)
    models = _models_for(state)
    catalog = await _analyst_catalog(state.user_id, state.options)
    rules = await _rule_texts(state.user_id, _selected_rule_ids(state))
    remaining = [s for s in state.section_plan if s.section_id not in done_ids]
    # 증분 재개 시 보존 절의 사실 대장을 루프에 시드한다 — 남은 절에 builds_on이
    # 걸려 있으면 건너뛴 완성 절의 확정값을 받아야 한다(행 meta에서 복원).
    loop_updates: dict = {}
    if done_ids:
        loop_updates["section_plan"] = remaining
        loop_updates["section_meta"] = kept_meta
    loop_state = state.model_copy(update=loop_updates) if loop_updates else state
    result = await run_write_loop(
        loop_state,
        retrieve=retrieve,
        client=_write_client,
        model=models["write"],
        plan_model=models["write_plan"],
        draft_store=_draft_store,
        analyst_catalog=catalog,
        rules=rules,
        chunk_loader=_chunk_loader,
        term_entries=await _term_entries(state.project_id),
        # 마커 상속용 전역 번호 매핑 — 조립 재번호와 같은 진실(채택 자료 수집 순서).
        chunk_to_global_fn=partial(_chunk_to_global_for_write, state.project_id),
        # 재개 라운드도 앞 절 전문·절 간 소거 참조를 잃지 않게 — 건너뛴 완성 절의
        # 본문을 행에서 넘긴다(남은 절만 도는 루프가 문서 순서를 알아야 한다).
        full_plan=state.section_plan,
        resume_texts={sid: working[sid][0] for sid in done_ids},
    )
    if done_ids:
        # 전체 계획 복원 + 보존 절 meta 병합 — 이후 단계(조립·저장)는 전체 절 기준.
        result = result.model_copy(
            update={
                "section_plan": state.section_plan,
                "section_meta": {**kept_meta, **result.section_meta},
            }
        )
    emit_phase(state.project_id, "writing", "completed")
    return auto_select_survivors(result)


async def assemble(state: ProjectState) -> ProjectState:
    """자동 채택된 후보를 조립·정적검사 후 HWPX 파일로 렌더.

    structure_complete 실패(누락 섹션)면 렌더를 건너뛰고 로깅한다 — 미완성 보고서를
    산출물로 내보내지 않는다(향후 FINAL 게이트로 사람에게 되돌릴 지점).
    """
    pid = state.project_id
    emit_phase(pid, "export", "started")
    emit_step(pid, "export", "통합·교정·HWPX 변환", "started")
    # 작성 중/직후에 사람이 고친 sections 행이 인메모리 후보보다 우선 — 이게 없으면
    # 미리보기에서 편집·재작성한 내용이 조립 때 조용히 덮어써진다(2026-08-09 지적).
    # resume 경로(runner)와 같은 규칙을 straight-through 경로에도 적용한다.
    try:
        state = overlay_working_copy(state, await _working_copy(pid))
    except Exception:
        logger.warning("assemble.working_copy_failed", project_id=str(pid), exc_info=True)
    # 인용 전역 번호화 — 절-로컬 [n]을 출처장 번호로 재작성(저장·검증·렌더 전부
    # 전역 번호 기준). 반드시 **dedup보다 먼저** — 로컬 번호↔청크 매핑은 "본문 고유
    # 번호의 첫 등장 순서 = cited_chunk_ids 순서"라는 위치 규약인데, dedup이 중복
    # 문단을 지우면(마커 가드는 유입만 막고 삭제는 ⊆로 허용) 등장 순서가 밀려 뒤쪽
    # 번호가 전부 옆 자료로 붙는다(2026-08-27 철강 6.2 실사고: 오귀속 25건 무더기,
    # 본문 (출처 17)의 실제 원천이 전역 16). 전역 번호는 자료 절대 번호라 이후
    # 삭제·재작성에 흔들리지 않는다. 실패는 비치명 — 로컬 번호로 계속한다.
    try:
        from src.services.sections.renumber import renumber_state

        state = await renumber_state(state)
    except Exception:
        logger.warning("assemble.renumber_failed", project_id=str(pid), exc_info=True)
    # 3층 국소 재작성(로드맵 2026-08-20) — 절 간 중복 문단을 참조 전환으로 압축.
    # renumber 뒤(위 규약). 실패·거부는 원문 유지라 비치명.
    if settings.write_dedup_rewrite:
        try:
            from src.services.qa.dedup_rewrite import dedup_rewrite_state

            emit_step(pid, "export", "중복 문단 압축", "started")
            state, n_rw = await dedup_rewrite_state(state, model=_models_for(state)["verify"])
            emit_step(pid, "export", "중복 문단 압축", "completed")
            logger.info("assemble.dedup_rewrite", project_id=str(pid), n_rewritten=n_rw)
        except Exception:
            logger.warning("assemble.dedup_rewrite_failed", project_id=str(pid), exc_info=True)
    drafts, result = check_assembled(state)
    logger.info(
        "assemble.done",
        project_id=str(state.project_id),
        selected=len(drafts),
        structure_ok=result.passed,
        detail=result.detail,
    )
    # 선택 확정 섹션을 정규 테이블에 저장 — 사후 조회·편집(/sections)의 원천.
    # 렌더 성공 여부와 무관하게 저장한다(부분 완성도 열람 가능해야 함).
    await _section_store(state)
    if not result.passed or not drafts:
        # 완성 게이트(2026-08-13) — 빈 절을 실은 채 completed로 마감된 실사고의 재발
        # 방지. 완성분은 위에서 저장돼 미리보기로 열람·재작성할 수 있고, 실행 자체는
        # 실패로 표면화한다(렌더·PM검증 생략 — 미완성 보고서에 비용을 쓰지 않는다).
        detail = result.detail or "선택된 초안 없음"
        emit_step(pid, "export", "통합·교정·HWPX 변환", "failed")
        raise IncompleteReportError(f"보고서를 완성할 수 없습니다 — {detail}")
    # 버전 스냅샷 — 완성 게이트를 지난 본문이 곧 한 버전이다(reason=assemble).
    # 같은 내용의 재조립은 지문이 걸러 새 버전을 만들지 않는다. 실패는 비치명.
    try:
        from src.services.sections.versions import snapshot_report_standalone

        await snapshot_report_standalone(pid, reason="assemble")
    except Exception:
        logger.warning("assemble.version_snapshot_failed", project_id=str(pid), exc_info=True)
    if settings.pm_verify_enabled and drafts:
        emit_step(pid, "export", "PM 검증 리포트", "started")
        try:
            n_findings = await _pm_verifier(state)
            emit_step(pid, "export", "PM 검증 리포트", "completed")
            logger.info(
                "assemble.pm_verify", project_id=str(state.project_id), n_findings=n_findings
            )
        except Exception:
            # 경고 리포트는 품질 보조 — 실패해도 렌더·완료를 막지 않는다.
            logger.warning(
                "assemble.pm_verify_failed", project_id=str(state.project_id), exc_info=True
            )
            emit_step(pid, "export", "PM 검증 리포트", "failed")
    # 여기 도달 = 완성 게이트 통과(전 절 작성됨) — 렌더는 무조건 수행한다.
    # 출처 최종장 — 재개 복원 state는 sources가 비어 있어 렌더 직전 DB에서 채운다.
    try:
        refs = await _adopted_source_refs(state.project_id)
        if refs and not state.sources:
            state = state.model_copy(update={"sources": refs})
    except Exception:
        logger.warning("assemble.sources_load_failed", project_id=str(pid), exc_info=True)
    # 약어 사전 — 설명 열을 LLM 1콜(최저가)로 채우고 영속화(다운로드 재렌더용).
    glossary: dict[str, dict[str, str]] | None = None
    try:
        from src.services.export.glossary import build_glossary, persist_glossary

        # 코루틴 상한 벨트 - LLM 호출이 응답 없이 영구 정지한 실사례(2026-08-21 v6
        # 조립, 11분 무응답·비용 동결). 용어집은 장식이라 초과는 건너뛰는 게 정답.
        glossary = await asyncio.wait_for(
            build_glossary(state), timeout=settings.glossary_timeout_s
        )
        await persist_glossary(state.project_id, glossary)
    except Exception:
        # 설명은 장식 — 실패해도 풀네임만으로 렌더를 계속한다.
        logger.warning("assemble.glossary_failed", project_id=str(pid), exc_info=True)
    # (표지 뒤 요약문 생성·렌더는 r6에서 제거 — 최종 산출물에 싣지 않기로 함, 2026-08-13.)
    # 표지 작성자 — 소유자 이름. 실패해도 작성자 줄만 빠진다(렌더는 계속).
    if not state.author:
        try:
            state = state.model_copy(update={"author": await _owner_name(state.user_id)})
        except Exception:
            logger.warning("assemble.author_load_failed", project_id=str(pid), exc_info=True)
    # HWPX 조립은 순수 파이썬 CPU 작업(수 초) — 루프에서 돌리면 그동안 모든 요청·
    # WebSocket이 멈춘다(코어 수 무관, 루프는 싱글 스레드).
    path = await asyncio.to_thread(_exporter, state, glossary)
    logger.info("assemble.exported", project_id=str(state.project_id), path=str(path))
    emit_step(pid, "export", "통합·교정·HWPX 변환", "completed")
    # export/completed 가 프론트의 '완료' 신호(별도 done 프레임 없음).
    emit_phase(pid, "export", "completed")
    return state
