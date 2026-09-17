"""자체 평가 표 표기 — 작성기가 스스로 매긴 점수·등급 표를 출처 자료의 값처럼 보이지 않게.

2026-09-16 알츠하이머 4.3: 리스크 매트릭스(발생 가능성 1~5 × 영향도 1~5 = RPN)가 자료
어디에도 없는 작성기 자체 산정이었는데, 문장에는 "(출처 18)"이 붙어 의견서가 그 점수를
준 것처럼 읽혔고 5.1이 "4.3절이 확정한 RPN 25"를 출발점으로 삼았다.

두 층으로 막는다: ① 작성 직후 결정층이 점수형 표(머리행에 발생 가능성·영향도·RPN·점수·
등급…)에 출처 마커가 없으면 표 제목에 '(자체 평가)'를 붙이거나(제목이 없으면 표 아래 한 줄),
② 검증 카드가 표기 없는 점수형 표를 경고한다(옛 절·수동 편집분).
"""

from __future__ import annotations

import re

_TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
_SEP_LINE_RE = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_CAPTION_RE = re.compile(r"^\s*(?:\[\s*표[^\]]*\]|표\s*[\d\-]*\s*[:：])\s*(.+?)\s*$")
_SCORE_HEADER_RE = re.compile(
    r"발생\s*가능성|영향도|RPN|우선\s*순위|점수|등급|가중치|평점|중요도|시급성|난이도|"
    r"\bscore\b|\bpriority\b|\brisk\s*level\b|\brating\b",
    re.I,
)
_MARK_RE = re.compile(r"\(출처\s*\d+(?:\s*,\s*\d+)*\s*\)|\[\d+\]")
_LABELED_RE = re.compile(r"자체\s*평가|자체평가|작성자\s*평가|AI\s*산정|산정\s*기준|자체\s*산정")
SELF_ASSESSED_SUFFIX = " (자체 평가)"
SELF_ASSESSED_NOTE = (
    "※ 위 표의 점수·등급은 근거 자료의 값이 아니라 작성 과정에서 산정한 자체 평가임"
)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _tables(lines: list[str]) -> list[tuple[int, int]]:
    """(시작, 끝) 줄 인덱스 — 연속된 표 줄 묶음."""
    out: list[tuple[int, int]] = []
    i = 0
    while i < len(lines):
        if not _TABLE_LINE_RE.match(lines[i]):
            i += 1
            continue
        start = i
        while i < len(lines) and _TABLE_LINE_RE.match(lines[i]):
            i += 1
        if i - start >= 2:
            out.append((start, i - 1))
    return out


def _caption_index(lines: list[str], start: int) -> int | None:
    """표 위 두 줄 안의 '표: …' 캡션 줄."""
    for j in range(start - 1, max(-1, start - 3), -1):
        if lines[j].strip() == "":
            continue
        return j if _CAPTION_RE.match(lines[j]) else None
    return None


def _is_score_table(lines: list[str], start: int, end: int) -> bool:
    header = next((ln for ln in lines[start : end + 1] if not _SEP_LINE_RE.match(ln)), "")
    cells = _cells(header)
    if not any(_SCORE_HEADER_RE.search(c) for c in cells):
        return False
    # 점수 열에 실제 숫자가 있어야 '산정 표'다 — 제목만 점수인 서술 표는 아니다.
    score_cols = [i for i, c in enumerate(cells) if _SCORE_HEADER_RE.search(c)]
    numeric = 0
    for ln in lines[start + 1 : end + 1]:
        if _SEP_LINE_RE.match(ln):
            continue
        row = _cells(ln)
        numeric += sum(
            1 for i in score_cols if i < len(row) and re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", row[i])
        )
    return numeric >= 2


def self_assessed_tables(content: str) -> list[tuple[int, int, int | None, bool]]:
    """(표 시작, 표 끝, 캡션 줄 또는 None, 이미 표기됨) — 출처 마커가 붙은 표는 뺀다."""
    lines = (content or "").split("\n")
    out: list[tuple[int, int, int | None, bool]] = []
    for start, end in _tables(lines):
        if not _is_score_table(lines, start, end):
            continue
        cap = _caption_index(lines, start)
        block = "\n".join(lines[start : end + 1]) + ("\n" + lines[cap] if cap is not None else "")
        if _MARK_RE.search(block):
            continue  # 출처가 달린 점수 표는 자료의 값이다
        after = lines[end + 1] if end + 1 < len(lines) else ""
        labeled = bool(
            (cap is not None and _LABELED_RE.search(lines[cap])) or _LABELED_RE.search(after)
        )
        out.append((start, end, cap, labeled))
    return out


def label_self_assessed_tables(content: str) -> tuple[str, int]:
    """표기 없는 점수형 표에 '(자체 평가)'를 붙인다 — 캡션이 있으면 접미, 없으면 표 아래 한 줄."""
    found = self_assessed_tables(content)
    if not found:
        return content, 0
    lines = content.split("\n")
    n = 0
    # 뒤에서부터 고쳐야 앞의 줄 번호가 안 밀린다
    for start, end, cap, labeled in reversed(found):
        if labeled:
            continue
        if cap is not None:
            lines[cap] = lines[cap].rstrip() + SELF_ASSESSED_SUFFIX
        else:
            lines.insert(end + 1, SELF_ASSESSED_NOTE)
        n += 1
    return "\n".join(lines), n


def self_assessed_issues(content: str) -> list[str]:
    """표기 없는 점수형 표 설명 — 검증 카드용(옛 절·수동 편집분)."""
    lines = (content or "").split("\n")
    out: list[str] = []
    for start, _end, cap, labeled in self_assessed_tables(content):
        if labeled:
            continue
        title = ""
        if cap is not None:
            m = _CAPTION_RE.match(lines[cap])
            title = (m.group(1) if m else lines[cap]).strip()
        name = f"표 '{title[:40]}'" if title else f"{start + 1}행의 표"
        out.append(
            f"{name}의 점수·등급은 출처 없이 산정된 값 — 제목에 '(자체 평가)' 표기가 필요하고,"
            " 그 점수를 인용하는 문장에 출처 마커를 달면 안 됨"
        )
    return out
