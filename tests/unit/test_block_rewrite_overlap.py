"""블록 재작성 반환문의 이웃 문단 잘라내기 — 2026-09-04 철강 2.1 실측(v8~v10 중복 4문단)."""

from __future__ import annotations

from src.services.sections.edit import trim_block_overlap

BEFORE = "ㅇ 앞 문단은 클러스터 분석 결과를 다룬다(출처 22)"
BLOCK = "- 거점별로 특화 방향이 구분되어 포항은 수소환원 전환에 강점을 보유함(출처 22)"
AFTER = "ㅇ 뒤 문단은 중국의 이중 경로를 다룬다(출처 12)"
CONTENT = f"{BEFORE}\n\n{BLOCK}\n\n{AFTER}"


def test_이웃_문단이_딸려_오면_양끝에서_잘라낸다() -> None:
    returned = f"{BEFORE}\n\n- 거점별 특화 방향: 포항은 수소환원 전환(출처 22)\n\n{AFTER}"
    assert trim_block_overlap(returned, CONTENT, BLOCK) == (
        "- 거점별 특화 방향: 포항은 수소환원 전환(출처 22)"
    )


def test_이웃이_없으면_그대로() -> None:
    returned = "- 새로 고친 블록 문장(출처 22)\n- 두 번째 줄(출처 22)"
    assert trim_block_overlap(returned, CONTENT, BLOCK) == returned


def test_원래_블록_자신은_이웃이_아니다() -> None:
    """블록을 뺀 나머지와 대조하므로, 블록을 그대로 되돌려도 잘리지 않는다."""
    assert trim_block_overlap(BLOCK, CONTENT, BLOCK) == BLOCK


def test_전부_이웃이면_판단을_보류한다() -> None:
    returned = f"{BEFORE}\n\n{AFTER}"
    assert trim_block_overlap(returned, CONTENT, BLOCK) == returned


def test_짧은_제목_줄은_우연히_같아도_안_자른다() -> None:
    content = "□ 소결\n\n" + CONTENT
    returned = "□ 소결\n- 고친 문장(출처 22)"
    assert trim_block_overlap(returned, content, BLOCK) == returned
