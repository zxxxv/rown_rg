"""파트 내부 번호 잔재 세정 — 분할 작성기가 흘린 `###` 헤딩과 유령 소절 참조.

E4 정독(2026-09-08): 3.3절에 `###` 헤딩이 남고 "3.3.2~3.3.7에서 확정한", "(3.3.6 참조)"
같은 파트 번호 참조가 8회 노출됐다. 우리 문서엔 절 아래 소절 번호 체계가 없어(개조식만)
독자에겐 존재하지 않는 소절이다. 헤딩은 개조식 대주제(□)로 내리고, 파트 번호 참조는
"앞 파트"로 바꾼다 — 결정적이고 내용 손실이 없다.
"""

from __future__ import annotations

import re

_MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
# "(3.3.2 참조)", "(3.3.2, 3.3.3 참조)", "3.3.2~3.3.7에서", "3.3.6절 참조"
_PART_REF_PAREN_RE = re.compile(
    r"\(\s*\d+\.\d+\.\d+(?:\s*[,~·]\s*\d+\.\d+\.\d+)*\s*(?:절)?\s*참조\s*\)"
)
_PART_REF_INLINE_RE = re.compile(
    r"\d+\.\d+\.\d+(?:\s*[,~·]\s*\d+\.\d+\.\d+)*\s*(?:절)?\s*(참조|에서|의)"
)


def scrub_part_artifacts(text: str) -> tuple[str, int]:
    """(세정된 본문, 교정 수)."""
    out, n1 = _MD_HEADING_RE.subn(r"□ \1", text)
    out, n2 = _PART_REF_PAREN_RE.subn("(앞 파트 참조)", out)
    # 조사(에서·의)는 붙여 쓰고 '참조'만 띄운다 — "앞 파트에서 확정한", "앞 파트 참조".
    out, n3 = _PART_REF_INLINE_RE.subn(
        lambda m: "앞 파트 참조" if m.group(1) == "참조" else "앞 파트" + m.group(1), out
    )
    return out, n1 + n2 + n3
