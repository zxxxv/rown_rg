"""0053 자료 유형에 'patent' 추가 — 특허 커넥터 산출물은 웹 검색이 아니다.

특허 커넥터(services/research/patents)가 만드는 자료는 KIPRIS API 집계다. 그런데
저장할 때 source_type='web_search'로 들어가 **사실과 다른 값**이 됐고, 그 거짓이
두 곳으로 샜다(2026-09-07 발견):

- 참고문헌: `_source_entry`가 web_search면 "(YYYY.MM.DD HH:MM 검색)"을 찍는다.
  검색이 아니라 조회이고, 재현 근거는 시각이 아니라 **검색식**이다.
- 자료 검토 게이트: API 집계는 검색식이 자료 안에 적혀 있어 **재현 가능**하고 웹
  글은 아니다. 성격이 다른 자료가 구분 없이 섞여 사람의 취사선택을 흐린다.

CHECK 제약이라 값 추가에 마이그레이션이 필요하다. 데이터 변경은 없다 — 기존 행은
그대로 두고 앞으로 만들어지는 특허 자료만 새 값을 쓴다.

Revision ID: 0053
Revises: 0052
Create Date: 2026-09-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0053"
# 0051(insights 칼럼 drop)은 여전히 딴 세션 미커밋이라 저장소에 없다 — 부모로 두면
# 운영 migrate가 KeyError로 죽는다(2026-09-05 실사고). 커밋된 머리인 0052에 붙인다.
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "project_sources"
# **DB에 실제로 있는 이름**을 리터럴로 쓴다. op.drop_constraint에 논리명을 넘기면
# metadata의 naming_convention이 접두사를 한 번 더 붙여 실제와 어긋난 이름을 만든다
# (2026-09-07 실측: 'ck_project_sources_project_sources_source_type_check'를 지우려다
# UndefinedObject). 모델의 선언명과 DB 이름이 예전부터 갈라져 있어 생기는 일이라,
# 여기서는 추측하지 않고 있는 그대로를 적는다.
_CONSTRAINT = "ck_project_sources_ck_project_sources_source_type"
_OLD = "source_type IN ('library', 'upload', 'web_search')"
_NEW = "source_type IN ('library', 'upload', 'web_search', 'patent')"


def _swap(check: str) -> None:
    op.execute(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CONSTRAINT}")
    op.execute(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CONSTRAINT} CHECK ({check})")


def upgrade() -> None:
    _swap(_NEW)


def downgrade() -> None:
    # 되돌리려면 'patent' 행이 남아 있으면 안 된다 — 웹 검색으로 되돌려 놓는다
    # (그 값이 원래 이 자료들이 저장되던 자리다).
    op.execute(f"UPDATE {_TABLE} SET source_type = 'web_search' WHERE source_type = 'patent'")
    _swap(_OLD)
