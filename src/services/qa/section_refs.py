"""절 참조 정합성 — 본문의 "N.N절 …" 참조가 지금 목차의 그 절을 가리키는지(결정적, LLM 없음).

2026-09-16 알츠하이머 정독: "4.1절이 수행할 사업성 분석", "4.1절의 기술성 분석에서는"이
네 문장 남았는데 지금 4.1은 'SWOT 분석'이다. 출처는 이전 판 보고서·검토 의견서가 쓰던
옛 목차의 절 번호를 작성기가 그대로 옮긴 것(자료 역할 태그가 뿌리를 막고, 이 검사가 잔재를
잡는다). 목차를 고쳐 절이 밀리거나 이름이 바뀐 뒤에도 같은 병리가 난다.

판정 규칙(정밀도 우선):
- 참조 뒤에 붙은 '주제 명사구'(…분석/검토/현황/전략/평가/모델/로드맵/동향/요인/방안/계획/개요)만
  본다. "4.1절이 확인한 기술 차별성"처럼 절의 산출을 서술한 것은 제목 참조가 아니라 건너뛴다.
- 명사구의 핵심어(접미 앞 낱말)가 대상 절 제목에 없으면 불일치. "약점 분석"→'SWOT 분석
  (강점, 약점…)'은 '약점'이 제목에 있어 통과, "사업성 분석"→같은 제목은 불일치.
- 목차에 없는 절 번호는 그 자체로 불일치.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

_REF_RE = re.compile(r"(?<![\d.])(\d{1,2})\.(\d{1,2})절")
_TOPIC_SUFFIX = "분석|검토|현황|전략|평가|모델|로드맵|동향|요인|방안|계획|개요|전망|제언|진단"
_TOPIC_RE = re.compile(
    rf"([가-힣A-Za-z0-9·\s]{{1,24}}?(?:{_TOPIC_SUFFIX}))"
    r"(?=[\s(,.·;:)]|$|에서|으로|에|은|는|이|가|을|를|의|과|와|도|로)"
)
_PARTICLES = ("이", "가", "의", "은", "는", "을", "를", "에서", "에", "과", "와", "도", "로")
_WINDOW = 28
_GENERIC = {"분석", "검토", "현황", "전략", "평가", "모델", "동향", "요인", "방안", "계획", "개요"}


def outline_labels(chapters: Sequence[Any]) -> dict[str, str]:
    """config.outline.chapters → {"4.1": "SWOT 분석 (…)"}. 번호는 위치다(effective_plan과 같음)."""
    out: dict[str, str] = {}
    for ci, ch in enumerate(chapters or [], start=1):
        sections = (ch or {}).get("sections") if isinstance(ch, dict) else None
        for si, sec in enumerate(sections or [], start=1):
            title = str((sec or {}).get("title") or "") if isinstance(sec, dict) else ""
            out[f"{ci}.{si}"] = title
    return out


def _norm(s: str) -> str:
    return re.sub(r"[\s·()（）,.\-—/]", "", s).lower()


_VERBAL_END_RE = re.compile(r"(?:한|된|할|하는|되는|같이|따라|따른|위한|대한|관한)$")
# 제목 인용은 짧다("사업성 분석"·"기술성 분석"). 이보다 길면 절의 산출을 서술한 문장이다
# ("2.1절이 정리한 경쟁사 제품 목록·규제 인증 현황") — 제목 대조가 성립하지 않는다.
_MAX_CONTENT_WORDS = 2


def _content_words(phrase: str) -> list[str]:
    """조사·관형형 동사('확인한'·'같이')를 뺀 실낱말 — 참조가 제목 인용인지 서술인지 가른다."""
    out: list[str] = []
    for w in re.split(r"\s+", phrase.strip()):
        if not w or w in _PARTICLES or len(w) < 2 or _VERBAL_END_RE.search(w):
            continue
        out.append(w)
    return out


def _core_word(phrase: str) -> str:
    """'이 수행할 사업성 분석' → '사업성'. 접미(분석 등) 바로 앞 낱말이 참조의 정체다."""
    words = [w for w in re.split(r"\s+", phrase.strip()) if w]
    if len(words) < 2 or len(_content_words(phrase)) > _MAX_CONTENT_WORDS:
        return ""
    core = words[-2]
    # 조사가 붙은 낱말("4.1절의")은 낱말이 아니라 잔재다
    for p in sorted(_PARTICLES, key=len, reverse=True):
        if core.endswith(p) and len(core) > len(p) + 1:
            core = core[: -len(p)]
            break
    if core in _PARTICLES or len(core) < 2:
        return ""
    return core


def section_ref_issues(content: str, labels: dict[str, str]) -> list[str]:
    """불일치 참조 설명 목록(중복 제거, 등장 순)."""
    if not content or not labels:
        return []
    issues: list[str] = []
    seen: set[str] = set()
    for m in _REF_RE.finditer(content):
        label = f"{int(m.group(1))}.{int(m.group(2))}"
        window = content[m.end() : m.end() + _WINDOW]
        if label not in labels:
            key = f"missing:{label}"
            if key not in seen:
                seen.add(key)
                issues.append(f"{label}절 참조 — 지금 목차에 {label}절이 없음")
            continue
        tm = _TOPIC_RE.match(window.lstrip())
        if tm is None:
            continue
        phrase = tm.group(1).strip()
        core = _core_word(phrase)
        if not core or core in _GENERIC:
            continue
        title = labels[label]
        # "약점·위협 요인"처럼 가운뎃점으로 묶인 핵심어는 조각마다 본다
        parts = [x for x in re.split(r"[·/,]", core) if x]
        if all(_norm(x) in _norm(title) for x in parts):
            continue
        key = f"{label}:{core}"
        if key in seen:
            continue
        seen.add(key)
        issues.append(
            f"{label}절 참조가 '{phrase}'를 가리키나 지금 {label}절은 '{title}' — "
            "옛 목차(이전 판·의견서)의 절 번호를 옮긴 문장으로 보임"
        )
    return issues
