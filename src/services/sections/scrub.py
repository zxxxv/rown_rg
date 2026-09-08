"""조립 시 결정적 세정 — 작성 잔재를 사람 손 없이 걷어낸다.

검출(게이트·PM 경고)만으로는 '사람 수정 없는 깔끔한 초안'이 안 된다 — 지워야 한다.
대상은 2026-08-15 검증런 실측 잔재: 출처 배정 메모("(출처 17 제외)"류 13건+, 3.3에만
8건), 재지정 메모("(출처 8, 19 중 8만 사용 → (출처 22))"), 마커 오염("(출превод처
25)"), 기형 callout 태그(정식 문법은 ::: callout(warn) 펜스), 내부 용어 '본 파트'.

원칙: 의미를 바꾸지 않는 결정적 치환만 한다. 템플릿을 좁게 잡아 정상 서술
("출처 12에서 제외된 품목" 같은 산문)을 먹지 않게 하고, 애매한 것은 남겨서
게이트·PM(leftover_artifacts 같은 패턴 계열)이 경고하게 둔다.
"""

from __future__ import annotations

import re

from src.core.citations import VARIANT_MARK_RE

# 재지정 메모 — 목표 마커만 남긴다: "(출처 8, 19 중 8만 사용 → (출처 22))" → "(출처 22)"
_REASSIGN_RE = re.compile(r"[^\S\n]*\(출처[^()]*→\s*\(출처\s*([\d,\s]+)\)\s*\)")
# 교체 메모 — 최종 번호만 남긴다: "(출처 56 대신 출처 106)" → "(출처 106)"(2026-08-31
# 철강 4.3 재작성 실측). 꼬리에 산문이 붙은 긴 변형("… 기준 — …")은 의미 판단이
# 필요해 남긴다 — 검출기(leftover_artifacts) 경고 몫.
_REPLACE_RE = re.compile(r"[^\S\n]*\(출처\s*[\d,\s]+\s*대신\s*출처\s*([\d,\s]+?)\s*\)")
# 배정 메모 — 번호 바로 뒤 조사(은/는)까지만 허용해 산문 오식을 막는다.
_MEMO_RES = (
    re.compile(r"[^\S\n]*\(출처\s*[\d,\s]+\s*(?:은|는)?\s*제외[^()]{0,30}\)"),
    re.compile(
        r"[^\S\n]*\(출처\s*[\d,\s]+\s*(?:은|는)?[^()]{0,15}(?:사용\s*불가|미사용)[^()]{0,30}\)"
    ),
    re.compile(r"[^\S\n]*\(출처\s*[\d,\s]+\s*(?:은|는)?[^()]{0,25}생략[^()]{0,10}\)"),
    # "(출처 26에 해당 없음 — 아래 항목 참조)" - v6 이관본 4.2 실측 신형(2026-08-27).
    re.compile(r"[^\S\n]*\(출처\s*[\d,\s]+\s*(?:에|은|는)?\s*해당\s*없음[^()]{0,40}\)"),
)
# 마커 오염 — "(출превод처 25" → "(출처 25". 뒤에 숫자가 와야 마커다.
_CORRUPT_MARKER_RE = re.compile(r"\(출[^\s처()]{1,12}처(?=\s*\d)")
# 화살표 재지정 메모 — "(출처 24 → 21)" → "(출처 21)"(2026-09-06 철강 2.2 실측). 재번호
# 과정의 화살표가 그대로 남은 형태로, 위 _REASSIGN_RE("… → (출처 n))")와 괄호 구조가 다르다.
# "(출처 24 → 출처 23)"·"(출처 2, 6 → 출처 2)"처럼 화살표 뒤에 라벨을 다시 쓴 변형도
# 같은 뜻이다(2026-09-08 E5 1.1·2.1 실측 4건 — 작성기의 자기 교정 흔적).
_ARROW_RENUMBER_RE = re.compile(r"\(출처\s*[\d,\s]+\s*→\s*(?:출처\s*)?([\d,\s]+?)\s*\)")
# 마커에 절 참조를 섞은 형태 — "(출처 48, 2.1절 참조)": 번호 마커와 참조 문구를 갈라
# "(출처 48) (2.1절 참조)"로. 섞인 채로는 재번호 정규식이 못 알아봐 로컬 번호가 유령으로
# 남는다(2026-09-08 E5 4.2 실측).
_MARKER_WITH_REF_RE = re.compile(r"\(출처\s*([\d,\s]+?)\s*[,;]\s*([\d.]+절\s*참조)\)")
# 범위 한정 메모 — "(출처 16, 18에 해당하지 않는 범위로 한정)"(2026-09-06 철강 3.3 실측).
# 출처 선택 메모 — "(출처 13, 17 중 출처 13 적용)": 후보 중 하나를 골랐다는 작성 메모가 마커
# 안에 남는다(2026-09-06 철강 3.1 재작성 실측, HWPX 본문에 그대로 노출). 고른 번호만 남긴다.
_PICK_MEMO_RE = re.compile(r"\(출처\s*[\d,\s]+\s*중\s*출처\s*(\d+)\s*적용\)")
# 마커 안 설명 메모 — "(출처 39 대신 출처 35 기준의 추격그룹 진단과 함께 …)": 교체 메모에 설명이
# 딸려 오면 종전 화살표·대신 규칙이 못 잡는다. 의미 판단이 필요해 세정하지 않고 검출만 한다
# (2026-08-31 결정 유지) — 사람이 검토 화면에서 고른다.
_REPLACE_MEMO_RE = re.compile(r"\(출처\s*\d+\s*대신\s*출처\s*(\d+)[^)]*\)")
# "(출처 5의 지적 대상 사업 기획 사례는 …)": 번호 뒤에 조사로 이어지는 설명 — 번호만 남긴다.
_EXPLAIN_MEMO_RE = re.compile(r"\(출처\s*(\d+(?:\s*,\s*\d+)*)의\s[^)]{6,}\)")
# 마커 바로 뒤 낙오 번호 " (11)" — 로컬 번호 표기가 마커 옆에 남은 것.
_STRAY_LOCAL_NO_RE = re.compile(r"(?<=\))\s\(\d{1,3}\)(?=\s|$)", re.M)
_SCOPE_MEMO_RE = re.compile(r"[^\S\n]*\(출처\s*[\d,\s]+\s*에\s*해당하지\s*않는[^()]{0,30}\)")
# 자료 부재 자백 줄 — 작성 안내문이 시키는 검증용 한 줄("(다음 항목은 확보된 자료에 관련
# 내용이 없어 다루지 못함: …)"). 검증 카드는 커버리지 판정으로 같은 정보를 따로 얻으므로
# 납품 본문에는 남기지 않는다(2026-09-06 철강 4장 실측 14곳). 줄 통째로, 뒤따르는 빈 줄까지.
_COVERAGE_GAP_LINE_RE = re.compile(
    r"^[ \t]*\(다음 항목은 확보된 자료에 관련 내용이 없어 다루지 못함:.*\)[ \t]*\n*",
    re.M,
)

# 게이트(leftover_artifacts)와 공유하는 검출 표면 — 세정이 걷는 것과 게이트가
# 경고하는 것이 같은 패턴이어야 "세정 밖 경로의 가시화"라는 분업이 성립한다.
# 문자 그대로 2벌로 살다 한쪽만 수리될 운명이었다(2026-09-03 통일). 라벨 문구는
# 게이트 경고 문구 그대로 — 바꾸면 화면·회귀 코퍼스의 경고 텍스트가 달라진다.
LEFTOVER_DETECT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_MEMO_RES[0], "출처 배정 메모('(출처 n 제외)')"),
    (_MEMO_RES[1], "출처 배정 메모(사용 불가·미사용)"),
    (_MEMO_RES[2], "출처 배정 메모(생략)"),
    (_MEMO_RES[3], "출처 배정 메모(해당 없음)"),
    (_CORRUPT_MARKER_RE, "오염된 출처 마커"),
    (_ARROW_RENUMBER_RE, "출처 재지정 화살표 메모('(출처 n → m)')"),
    (_PICK_MEMO_RE, "출처 선택 메모('(출처 n, m 중 출처 n 적용)')"),
    (_REPLACE_MEMO_RE, "출처 교체 메모('(출처 n 대신 출처 m …)')"),
    (_EXPLAIN_MEMO_RE, "출처 설명 메모('(출처 n의 …)')"),
    (_SCOPE_MEMO_RE, "출처 배정 메모(범위 한정)"),
)
# 기형 callout 태그 → 정식 펜스. 타입은 (warn)·type="warn" 어느 쪽이든 보존.
_CALLOUT_OPEN_RE = re.compile(r'<callout\s*(?:\(([a-z]+)\)|type="([a-z]+)")?\s*>')
_CALLOUT_CLOSE_RE = re.compile(r"</callout\s*>")
# 내부 작성 단위 용어 — 조사까지 짝을 맞춰 치환(파트/절은 받침이 달라 조사가 갈린다).
_BON_PART_SWAPS = (
    ("본 파트에서는", "이 절에서는"),
    ("본 파트에서", "이 절에서"),
    ("본 파트는", "이 절은"),
    ("본 파트를", "이 절을"),
    ("본 파트가", "이 절이"),
    ("본 파트의", "이 절의"),
    ("본 파트", "이 절"),
)


# 표 셀 값으로는 무의미한 회피 문구 — 작성 규칙이 금지하는데도 잔존한다(2026-08-21
# v6 정독, 결함 세대교체 3번). 실납품 관례인 "-"로 통일한다. 여기(조립 세정)가 정본이고
# HWPX 렌더(_clean_cell)는 세정 밖 경로(수동 편집·구버전)용 이중 방어로 남는다 —
# 생성단에서 걷어야 웹 미리보기·검사·내보내기가 같은 것을 본다.
EMPTY_CELL_VALUES = frozenset(
    {"자료 없음", "자료상 미제시", "상동", "해당 없음", "해당사항 없음", "N/A", "n/a"}
)
# 표 행 판별 - 셀 단위로만 치환한다. 산문의 "자료 없음"은 문장의 일부라 안 건드린다.
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")


def _scrub_table_cells(content: str) -> tuple[str, int]:
    lines = content.splitlines()
    n = 0
    for i, line in enumerate(lines):
        if not _TABLE_ROW_RE.match(line):
            continue
        cells = line.split("|")
        changed = False
        for j, cell in enumerate(cells):
            if cell.strip() in EMPTY_CELL_VALUES:
                # 원래 폭을 흉내 내 파이프 정렬을 덜 흔든다(렌더에는 무영향, diff 가독용).
                cells[j] = cell.replace(cell.strip(), "-")
                changed = True
                n += 1
        if changed:
            lines[i] = "|".join(cells)
    if not n:
        return content, 0
    joined = chr(10).join(lines)
    if content.endswith(chr(10)):
        joined += chr(10)
    return joined, n


def collapse_marker_memos(content: str) -> tuple[str, int]:
    """마커 안 메모를 목표 번호만 남기고 접는다 — **재번호 전에** 돌리는 결정적 세정.

    화살표·교체·선택 메모("(출처 24 → 출처 23)")는 번호를 품고 있어, 재번호 뒤에 접으면
    로컬 번호가 전역 번호 자리에 그대로 남아 오귀속이 된다(E5 실측: 1.1·2.1 4건이 재번호를
    비켜가 로컬 24·23 등이 본문에 노출). 작성 직후 정규화 사슬에서 먼저 접어 재번호가
    정상 마커로 읽게 한다. scrub_leftovers(조립)는 세정 밖 경로용 이중 방어로 그대로 둔다.
    """
    out = content
    n_total = 0
    for pattern, repl in (
        (_REASSIGN_RE, r" (출처 \1)"),
        (_REPLACE_RE, r" (출처 \1)"),
        (_ARROW_RENUMBER_RE, r"(출처 \1)"),
        (_PICK_MEMO_RE, r"(출처 \1)"),
        (_MARKER_WITH_REF_RE, r"(출처 \1) (\2)"),
    ):
        out, n = pattern.subn(repl, out)
        n_total += n
    return out, n_total


def scrub_leftovers(content: str) -> tuple[str, list[str]]:
    """(세정된 본문, 세정 내역). 내역이 비면 손대지 않은 것."""
    notes: list[str] = []
    out = content

    def _sub(pattern: re.Pattern[str], repl: str, label: str, text: str) -> str:
        new, n = pattern.subn(repl, text)
        if n:
            notes.append(f"{label} {n}건")
        return new

    # 라벨 정본화가 먼저다 — 뒤의 메모·마커 패턴이 전부 "출처" 라벨 기준이고,
    # 재번호(renumber)도 정본 라벨만 알아본다.
    out = _sub(VARIANT_MARK_RE, r"(출처 \1)", "마커 라벨 정본화(근거·자료→출처)", out)
    out = _sub(_REASSIGN_RE, r" (출처 \1)", "출처 재지정 메모 정리", out)
    out = _sub(_REPLACE_RE, r" (출처 \1)", "출처 교체 메모 정리", out)
    out = _sub(_ARROW_RENUMBER_RE, r"(출처 \1)", "출처 재지정 화살표 메모 정리", out)
    out = _sub(_PICK_MEMO_RE, r"(출처 \1)", "출처 선택 메모 정리", out)
    out = _sub(_MARKER_WITH_REF_RE, r"(출처 \1) (\2)", "마커 안 절 참조 분리", out)
    out = _sub(_EXPLAIN_MEMO_RE, r"(출처 \1)", "출처 설명 메모 정리", out)
    out = _sub(_STRAY_LOCAL_NO_RE, "", "마커 뒤 낙오 번호 제거", out)
    for i, memo in enumerate(_MEMO_RES):
        out = _sub(memo, "", f"출처 배정 메모 제거({i + 1})", out)
    out = _sub(_SCOPE_MEMO_RE, "", "출처 배정 메모 제거(범위 한정)", out)
    out = _sub(_CORRUPT_MARKER_RE, "(출처", "오염 마커 복구", out)
    out = _sub(_COVERAGE_GAP_LINE_RE, "", "자료 부재 자백 줄 제거", out)

    def _open(m: re.Match[str]) -> str:
        kind = m.group(1) or m.group(2) or "warn"
        return f"::: callout({kind})"

    new, n = _CALLOUT_OPEN_RE.subn(_open, out)
    if n:
        notes.append(f"callout 태그 정식 펜스화 {n}건")
    out = new
    out = _sub(_CALLOUT_CLOSE_RE, ":::", "callout 닫는 태그 정리", out)

    swapped = 0
    for old, new_s in _BON_PART_SWAPS:
        if old in out:
            swapped += out.count(old)
            out = out.replace(old, new_s)
    if swapped:
        notes.append(f"'본 파트' 용어 치환 {swapped}건")

    out, n_cells = _scrub_table_cells(out)
    if n_cells:
        notes.append(f"표 금지 셀 정리 {n_cells}건")
    return out, notes
