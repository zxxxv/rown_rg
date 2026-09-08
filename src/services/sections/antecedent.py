"""소거층 선행사 보호 — 지운 줄 바로 뒤가 지시어로 시작하면 그 줄을 되살린다.

E3 정독 실측: 절 간 소거층이 "두 후보"를 정의하던 문장을 지워 다음 줄 "두 후보는
각각 4.594점과…"의 지시 대상이 유령이 됐다. 중복이 한 줄 더 읽히는 것보다 지시어가
허공을 가리키는 게 독자에게 훨씬 나쁘다 — 그런 자리만 골라 원문 줄을 복원한다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_DEMONSTRATIVE_RE = re.compile(
    r"^\s*[□ㅇ\-*·]*\s*(?:두|세|네|해당|동|이러한|이들|양|위|상기|이\s+(?:두|세|네))\s"
)


def _key(line: str) -> str:
    return line.strip().lstrip("□ㅇ-*· ").strip()


def restore_antecedents(
    original: str, deduped: str, removed: Sequence[str]
) -> tuple[str, list[str]]:
    """(복원된 본문, 복원한 줄 목록). 지시어 뒤 줄이 없으면 그대로."""
    orig = original.split("\n")
    out = deduped.split("\n")
    out_keys = [_key(ln) for ln in out]
    restored: list[str] = []
    for r in removed:
        rk = _key(r)
        if not rk or rk in out_keys:
            continue
        idx = next((i for i, ln in enumerate(orig) if _key(ln) == rk), None)
        if idx is None:
            continue
        j = idx + 1
        while j < len(orig) and not orig[j].strip():
            j += 1
        if j >= len(orig) or not _DEMONSTRATIVE_RE.match(orig[j]):
            continue
        nk = _key(orig[j])
        k = next((i for i, key in enumerate(out_keys) if key == nk), None)
        if k is None:
            continue
        out.insert(k, orig[idx])
        out_keys.insert(k, rk)
        restored.append(r)
    return "\n".join(out), restored
