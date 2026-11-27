"""에이전트 필수 산출물 계약 — 프롬프트 산문의 '## 핵심 산출물' 목록을 기계가 읽는 계약으로.

2026-09-16 알츠하이머 정독: SWOT 에이전트 프롬프트에 "TOWS 표·이슈 트리·소결 (필수)"가
적혀 있었지만, 설계 브리프는 에이전트를 못 보고 핵심 포인트만으로 구성안을 만들었고,
파트 계획은 "구성안 밖 소주제 금지"로 그 구성안을 따랐다. 페르소나의 "필수"는 시스템
프롬프트 속 산문이라 어느 단계도 확인하지 않았다 — 내장 에이전트 23개 전부 같은 구조.

계약은 한 곳(AnalystSpec.required_outputs)에 두고 세 단계가 같은 목록을 읽는다:
① 설계 브리프 입력(구성안에 자리), ② 파트 계획(산출물마다 소주제 하나), ③ 작성 후
게이트(없으면 1회 보강 재생성, 그래도 없으면 절 meta에 남겨 화면에).

에이전트 JSON이 required_outputs를 명시하면 그것이 정본이고, 없으면 프롬프트의 산출물
목록에서 결정적으로 파생한다(개인 에이전트도 같은 규칙 — 프롬프트만 적어도 계약이 선다).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

OutputKind = Literal["table", "chart", "heading", "text"]


class RequiredOutput(BaseModel):
    """산출물 하나 — 이름(사람이 읽는), 형태, 본문에서 존재를 확인할 키워드."""

    name: str
    kind: OutputKind = "text"
    # 본문의 구조 줄(소제목·표 제목·굵은 머리)에 하나라도 있으면 '있음'. 대소문자 무시.
    keywords: list[str] = Field(default_factory=list)
    required: bool = True


_HEADING_RE = re.compile(r"^##\s*(?:핵심\s*)?산출물[^\n]*$", re.MULTILINE)
_NEXT_HEADING_RE = re.compile(r"^##\s", re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*[-*]\s+(.+?)\s*$", re.MULTILINE)
_PAREN_NOTE_RE = re.compile(r"\(([^()]*)\)")
_LATIN_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z&'/-]{1,}")
_SPLIT_RE = re.compile(r"\s*(?:→|/|,|·|및|\+|\bvs\b)\s*")
# 산출물 이름에 흔한 형태어 — 존재 판정 키워드로 쓰면 아무 절에나 맞는다.
_KO_STOP = frozenset(
    {
        "필수",
        "결과",
        "요약",
        "표",
        "그래프",
        "차트",
        "다이어그램",
        "매트릭스",
        "구조도",
        "흐름도",
        "플로우차트",
        "체계도",
        "맵",
        "명세서",
        "목록",
        "블록",
        "비교",
        "비교표",
        "상세",
        "총괄",
        "최종",
        "단위",
        "형태",
        "방식",
        "적용",
        "주요",
        "본",
        "사업",
        "기획",
        "분석",
        "도출",
        "현황",
        "기반",
        "설계",
        "명시",
        "산식",
        "가정값",
        "항목별",
        "구분표",
        "연도별",
        "단계별",
        "해당",
        "시",
        "사용",
        "데이터",
        "포함",
        "노출",
        "전체",
        "세부",
        "핵심",
        "관련",
        "대비",
        "의",
        "및",
        "등",
        "중",
        "각",
        "전",
        "후",
        "별",
        "내",
        "외",
        "간",
    }
)
_KIND_TABLE = ("표", "매트릭스", "명세서", "목록", "register", "table", "매트릭스표")
_KIND_CHART = (
    "그래프",
    "차트",
    "다이어그램",
    "맵",
    "히트맵",
    "구조도",
    "흐름도",
    "플로우차트",
    "체계도",
    "tree",
    "curve",
    "로드맵",
    "청사진",
)


def _kind_of(name: str) -> OutputKind:
    low = name.lower()
    if low.startswith("소결") or low.startswith("결론"):
        return "heading"
    if any(k in low for k in _KIND_CHART):
        return "chart"
    if any(k in low for k in _KIND_TABLE):
        return "table"
    return "text"


def _korean_phrases(text: str) -> list[str]:
    """이름을 뜻 단위로 갈라 마지막 두 낱말(형태어 제외)을 구절로 — "이슈 트리"·"해결 방향"."""
    out: list[str] = []
    for seg in _SPLIT_RE.split(text):
        words = [w for w in re.findall(r"[가-힣0-9]{2,}", seg) if w not in _KO_STOP]
        if not words:
            continue
        phrase = " ".join(words[-2:])
        if phrase not in out:
            out.append(phrase)
    return out


def keywords_for(name: str) -> list[str]:
    """산출물 이름 → 존재 판정 키워드(라틴 약어 우선, 한국어 구절 보조)."""
    head, _colon, _rest = name.partition(":")
    core = name if not _colon else head  # "소결: …"은 머리말이 곧 키워드
    body = _PAREN_NOTE_RE.sub(lambda m: f" {m.group(1)} ", core)
    latin = [t for t in _LATIN_TOKEN_RE.findall(body) if t.upper() != t.lower()]
    latin = [t for t in latin if not (t.islower() and len(t) < 4)]
    keys: list[str] = []
    for t in (*latin, *_korean_phrases(body)):
        if t and t not in keys:
            keys.append(t)
    if _colon and head.strip() and head.strip() not in keys:
        keys.insert(0, head.strip())
    return keys


def derive_required_outputs(prompt: str) -> list[RequiredOutput]:
    """프롬프트의 '## 핵심 산출물' 불릿 목록 → 계약. 목록이 없으면 빈 목록(계약 없음)."""
    m = _HEADING_RE.search(prompt or "")
    if m is None:
        return []
    tail = prompt[m.end() :]
    nxt = _NEXT_HEADING_RE.search(tail)
    block = tail[: nxt.start()] if nxt else tail
    out: list[RequiredOutput] = []
    for bm in _BULLET_RE.finditer(block):
        raw = bm.group(1).strip()
        notes = [n.strip() for n in _PAREN_NOTE_RE.findall(raw)]
        # "(해당 시 필수)"·"(설문 데이터 사용 시 필수)"처럼 조건부는 요구하지 않는다.
        conditional = any(("시 필수" in n) or ("해당" in n) for n in notes)
        name = _PAREN_NOTE_RE.sub(
            lambda mm: "" if "필수" in mm.group(1) else f"({mm.group(1)})", raw
        )
        name = re.sub(r"\s{2,}", " ", name).strip(" -—:")
        if not name:
            continue
        out.append(
            RequiredOutput(
                name=name[:80],
                kind=_kind_of(name),
                keywords=keywords_for(name),
                required=not conditional,
            )
        )
    return out
