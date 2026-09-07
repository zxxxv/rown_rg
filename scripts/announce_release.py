"""릴리스 노트를 네이버웍스 봇으로 알린다 - 배포의 마지막 단계.

화면을 만들어도 사람들은 보러 오지 않는다. 배포 직후 이 스크립트가 최신 릴리스의
요약과 링크를 활성 사용자 전원에게 보낸다.

    uv run python scripts/announce_release.py                    # 미리보기(기본)
    uv run python scripts/announce_release.py --send             # 실제 발송
    uv run python scripts/announce_release.py --send --to a@b.kr # 한 사람에게만(예행)
    uv run python scripts/announce_release.py --version 2026.09.05

기본이 미리보기인 이유: 되돌릴 수 없는 바깥 행동이다. 문구를 눈으로 보고
--send를 붙이는 손이 한 번 더 가야 나간다.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.changelog import Release, list_releases  # noqa: E402
from src.core.asyncio_compat import configure_event_loop  # noqa: E402
from src.core.config import settings  # noqa: E402
from src.db.models.user import User  # noqa: E402
from src.db.session import async_session_maker  # noqa: E402
from src.infrastructure.naver_works.bot import send_bot_text  # noqa: E402

configure_event_loop()

# 봇 말풍선은 길면 접힌다 - 앞 몇 줄만 넣고 나머지는 링크가 맡는다.
_MAX_LINES = 5

_TYPE_LABEL = {
    "change": "변경",
    "feat": "신규",
    "improve": "개선",
    "fix": "수정",
    "quality": "품질",
    "remove": "제거",
}
_TYPE_ORDER = ["change", "feat", "improve", "fix", "quality", "remove"]


def build_message(release: Release) -> str:
    entries = sorted(release.entries, key=lambda e: _TYPE_ORDER.index(e.type))
    lines = [f"[{_TYPE_LABEL[e.type]}] {e.title}" for e in entries[:_MAX_LINES]]
    rest = len(entries) - len(lines)
    if rest > 0:
        lines.append(f"…외 {rest}건")
    body = "\n".join(lines)
    head = f"\U0001f4e2 로운 리포트가 업데이트됐습니다 ({release.version})"
    return f"{head}\n{release.title}\n\n{body}"


def pick_release(version: str | None) -> Release:
    releases = list_releases()
    if not releases:
        raise SystemExit("릴리스 노트가 없다 - src/changelog/releases 를 먼저 쓴다")
    if version is None:
        return releases[0]
    for r in releases:
        if r.version == version:
            return r
    known = ", ".join(r.version for r in releases[:5])
    raise SystemExit(f"그런 버전이 없다: {version} (있는 것: {known})")


async def recipients(only: str | None) -> list[tuple[str, str]]:
    """(이메일, 이름) - 활성 사용자 전원. --to를 주면 그 한 사람만."""
    async with async_session_maker() as session:
        stmt = select(User).where(User.is_active.is_(True))
        if only:
            stmt = stmt.where(User.email == only)
        rows = (await session.execute(stmt)).scalars().all()
    return [(u.email, u.name) for u in rows]


async def main() -> int:
    parser = argparse.ArgumentParser(description="릴리스 노트를 봇으로 공지한다")
    parser.add_argument("--send", action="store_true", help="실제로 보낸다(기본은 미리보기)")
    parser.add_argument("--version", help="특정 버전(기본: 최신)")
    parser.add_argument("--to", help="이 이메일 한 사람에게만")
    args = parser.parse_args()

    release = pick_release(args.version)
    message = build_message(release)
    link = f"{settings.react_frontend_url.rstrip('/')}/updates"

    people = await recipients(args.to)
    if not people:
        raise SystemExit("받을 사람이 없다" + (f": {args.to}" if args.to else ""))

    print("─" * 60)
    print(message)
    print(f"[버튼] 자세히 보기 → {link}")
    print("─" * 60)
    print(f"받는 사람 {len(people)}명: {', '.join(e for e, _ in people[:5])}", end="")
    print(" …" if len(people) > 5 else "")

    if not args.send:
        print("\n미리보기만 했다. 실제로 보내려면 --send 를 붙인다.")
        return 0

    sent = failed = 0
    for email, _name in people:
        try:
            # 한 사람이 실패해도 나머지는 간다 - 전체가 멈추면 절반만 아는 상태가 된다.
            await send_bot_text(
                target_email=email,
                content_text=message,
                button_label="자세히 보기",
                button_uri=link,
            )
            sent += 1
        except Exception as e:  # noqa: BLE001 - 발송 실패는 기록하고 계속
            failed += 1
            print(f"  실패 {email}: {e}", file=sys.stderr)
        await asyncio.sleep(0.2)

    print(f"\n발송 {sent}건, 실패 {failed}건")
    return 1 if failed and not sent else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
