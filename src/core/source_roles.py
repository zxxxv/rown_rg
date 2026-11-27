"""자료 역할 — 1차 자료 / 이전 판 보고서 / 검토 의견서를 갈라 쓴다(2026-09-16).

알츠하이머 정독: 업로드된 두 파일(이 보고서의 이전 판 v1, 그 판을 검토한 의견서)이
1차 자료(시장 보고서·논문)와 같은 등급으로 근거팩에 들어가 전체 인용의 38%(4.3절 64%)를
차지했다. 결과: ① 보고서가 자기 이전 판을 근거로 인용, ② 이전 판·의견서의 절 번호
("4.1절 사업성 분석")가 이 보고서의 절 번호인 양 본문에 남음, ③ 의견서의 지적("리스크
매트릭스 미구성")이 리스크 항목으로 둔갑.

역할별 처리:
- primary(기본): 종전 그대로.
- prior_draft(이전 판 보고서): 근거팩에 남되 비중을 캡하고(cap_prior_draft), 프롬프트
  라벨에 "이 문서의 절 번호는 우리 목차가 아님·수치는 1차 자료 우선"을 붙이며, 결정층
  후보 선택에서 1차 자료보다 뒤로 민다. 참고문헌에는 [이전 판 보고서]로 구분한다.
- review_memo(검토 의견서): 근거가 아니라 요구사항이다. 근거팩에서 빼고(인용 불가)
  본문 지시(guidance)로만 싣는다.

역할은 project_sources.metadata.role에 둔다(마이그레이션 없음). 업로드 때 파일명으로
자동 제안하고(role_auto), 사람이 자료 화면에서 바꾼다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from src.core.types import RetrievedChunk

SourceRole = Literal["primary", "prior_draft", "review_memo"]
SOURCE_ROLES: tuple[SourceRole, ...] = ("primary", "prior_draft", "review_memo")
ROLE_LABELS: dict[str, str] = {
    "primary": "1차 자료",
    "prior_draft": "이전 판 보고서",
    "review_memo": "검토 의견서",
}
# 이전 판 보고서 청크가 근거팩에서 차지할 수 있는 최대 비율(최소 2건은 남긴다).
PRIOR_DRAFT_MAX_SHARE = 0.3
PRIOR_DRAFT_MIN_KEEP = 2
# 검토 의견서를 지시로 실을 때의 글자 상한 — 의견서 전체가 지시가 되면 근거팩을 밀어낸다.
REVIEW_MEMO_NOTE_CHARS = 3000

_REVIEW_RE = re.compile(r"의견서|검토\s*의견|검토서|리뷰|review|comment|피드백|feedback", re.I)
_PRIOR_RE = re.compile(
    r"(?:^|[_\s\-(])v\s?\d+(?:[._]\d+)?(?:[_\s\-).]|$)|수정본|초안|draft|이전\s*판|구판|보고서_v|"
    r"보고서\s*v\d|_rev\d|최종본|revised",
    re.I,
)


def infer_role_from_filename(name: str) -> SourceRole | None:
    """파일명으로 역할을 제안한다 — 의견서·검토가 우선, 그다음 판 표기(v1·수정본·초안)."""
    stem = (name or "").rsplit("/", 1)[-1]
    if _REVIEW_RE.search(stem):
        return "review_memo"
    if _PRIOR_RE.search(stem):
        return "prior_draft"
    return None


def role_of_meta(meta: Mapping[str, object] | None) -> SourceRole:
    raw = str((meta or {}).get("role") or "primary")
    return raw if raw in SOURCE_ROLES else "primary"  # type: ignore[return-value]


def prompt_note_for_role(role: str) -> str:
    """근거 라벨에 붙는 역할 표기 — 1차 자료는 빈 문자열(형식 불변)."""
    if role == "prior_draft":
        return (
            "이전 판 보고서 — 이 문서 안의 절 번호·장 제목은 우리 목차가 아니다,"
            " 참조로 옮기지 마라; 같은 수치가 1차 자료에 있으면 그쪽을 인용하라"
        )
    if role == "review_memo":
        return "검토 의견서 — 근거가 아니라 요구사항이다"
    return ""


def partition_review_memos(
    chunks: Sequence[RetrievedChunk],
) -> tuple[list[RetrievedChunk], list[RetrievedChunk]]:
    """검토 의견서 청크를 근거팩에서 뗀다 — (남는 팩, 의견서 청크)."""
    memos = [c for c in chunks if c.source_role == "review_memo"]
    if not memos:
        return list(chunks), []
    return [c for c in chunks if c.source_role != "review_memo"], memos


def cap_prior_draft(
    chunks: Sequence[RetrievedChunk],
    *,
    max_share: float = PRIOR_DRAFT_MAX_SHARE,
    min_keep: int = PRIOR_DRAFT_MIN_KEEP,
) -> list[RetrievedChunk]:
    """이전 판 보고서 청크의 비중을 캡한다 — 검색 순서(점수순)를 지키며 초과분만 뺀다.

    이전 판은 이 보고서와 같은 주제·같은 용어라 검색에서 늘 상위에 몰린다. 캡이 없으면
    근거팩의 절반이 자기 이전 판이 되고 1차 자료가 밀린다(2026-09-16 실측 38%).
    """
    total = sum(1 for c in chunks if not c.is_summary)
    if total == 0:
        return list(chunks)
    allowed = max(min_keep, int(total * max_share))
    out: list[RetrievedChunk] = []
    kept_prior = 0
    for c in chunks:
        if c.is_summary or c.source_role != "prior_draft":
            out.append(c)
            continue
        if kept_prior < allowed:
            out.append(c)
            kept_prior += 1
    return out


def review_memo_note(
    memos: Sequence[RetrievedChunk], *, limit: int = REVIEW_MEMO_NOTE_CHARS
) -> str:
    """의견서 청크 → 작성 지시 한 덩어리. 인용 금지를 못 박는다."""
    if not memos:
        return ""
    body: list[str] = []
    used = 0
    for c in memos:
        text = " ".join((c.content or "").split())
        if not text:
            continue
        room = limit - used
        if room <= 0:
            break
        piece = text[:room]
        body.append(f"- {piece}")
        used += len(piece)
    if not body:
        return ""
    return (
        "검토 의견서의 요구사항(근거가 아니다 — 인용 마커를 달지 말고, 이 문서 안의 절 번호를"
        " 우리 목차로 옮기지 마라. 요구 내용만 본문 구성에 반영하라):\n" + "\n".join(body)
    )
