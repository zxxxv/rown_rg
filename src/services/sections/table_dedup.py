"""절 간 표 재게재 소거 — 앞 절과 사실상 같은 표를 뒤 절에서 참조 한 줄로 바꾼다.

문장 단위 소거층(cross_dedup)은 여러 줄짜리 표 블록을 못 본다 — E3 정독 실측:
1.2절 가용예산 표가 4.3절에 통째로 다시 실림. 표는 값의 덩어리라 재게재는 분량
낭비이자 두 판이 어긋날 때 수치 불일치의 진원이다(E2: 매칭 표 16↔17·22↔20).

판정은 결정적: 머리행이 같고 본문 행의 80% 이상이 앞 절 표에 있으면 재게재.
차트 펜스(```chart) 안의 표는 건드리지 않는다(원본 보관 규약). 지운 자리엔
"(표는 n.m절 참조 — 제목)" 한 줄을 남겨 독자 동선을 끊지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_TITLE_RE = re.compile(r"^\s*표\s*[:：]\s*(.+?)\s*$")
_ROW_RE = re.compile(r"^\s*\|.*\|")
_SEP_RE = re.compile(r"^\s*\|[\s\-:|]+\|\s*$")


def _norm(row: str) -> str:
    return re.sub(r"\s+", "", re.sub(r"\(출처[^)]*\)", "", row)).strip("|")


def _blocks(lines: list[str]) -> list[tuple[int, int, str, str, list[str]]]:
    """(시작, 끝(exclusive), 제목, 머리행, 본문행들) — 펜스 밖 마크다운 표만."""
    out: list[tuple[int, int, str, str, list[str]]] = []
    in_fence = False
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.strip().startswith("```"):
            in_fence = not in_fence
            i += 1
            continue
        if in_fence or not _ROW_RE.match(ln):
            i += 1
            continue
        start = i
        j = i
        while j < len(lines) and _ROW_RE.match(lines[j]):
            j += 1
        rows = lines[start:j]
        body = [_norm(r) for r in rows if not _SEP_RE.match(r)]
        if len(body) >= 3:  # 머리행 + 본문 2행 이상만 표로 본다
            title = ""
            t = start - 1
            while t >= 0 and not lines[t].strip():
                t -= 1
            if t >= 0:
                m = _TITLE_RE.match(lines[t])
                if m:
                    title = m.group(1)
                    start = t
            out.append((start, j, title, body[0], body[1:]))
        i = j
    return out


def dedup_tables_across(
    labeled: Sequence[tuple[str, str]], *, threshold: float = 0.8
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """(라벨, 본문) 문서 순서 목록 → (바뀐 본문 by 라벨, 소거 표 제목 by 라벨)."""
    seen: list[tuple[str, str, set[str], str]] = []  # (라벨, 머리행, 본문행 집합, 제목)
    new_contents: dict[str, str] = {}
    removed: dict[str, list[str]] = {}
    for label, content in labeled:
        lines = content.split("\n")
        blocks = _blocks(lines)
        cuts: list[tuple[int, int, str]] = []
        for start, end, title, head, body in blocks:
            body_set = set(body)
            match = None
            for p_label, p_head, p_body, p_title in seen:
                if p_head != head or not body_set:
                    continue
                overlap = len(body_set & p_body) / len(body_set)
                if overlap >= threshold:
                    match = (p_label, p_title)
                    break
            if match:
                shown = title or match[1]
                note = f"(표는 {match[0]}절 참조" + (f" — {shown}" if shown else "") + ")"
                cuts.append((start, end, note))
            else:
                seen.append((label, head, body_set, title))
        if cuts:
            for start, end, note in reversed(cuts):
                lines[start:end] = [note]
                removed.setdefault(label, []).append(note)
            new_contents[label] = "\n".join(lines)
    return new_contents, removed
