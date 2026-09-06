"""누적 전문 전달(실험 E) — 앞 절 전문을 캐시 가능한 메시지 스택으로 싣는다.

값 주입(사실 대장)이 "어떤 값을 인용 가능하게 받나"라면, 이 스택은 "무엇이 이미
쓰였나"다 — 절 간 중복(같은 문장·표·차트 반복)·수치 어긋남·연결 단절은 구조화 값
주입만으로 안 잡히던 병리다(2026-09-06 A팔 정독: 같은 차트 3회 반복, 매칭 13↔14건).
둘은 역할이 달라 함께 간다: 인용은 이 스택에서 못 한다 — 앞 절 본문의 (출처 n)·[n]은
그 절의 로컬 번호라 베끼면 오귀속이 된다(8/29 정독 최대 병리). 인트로가 명시적으로
금지하고, 인용 가능한 값은 사실 대장 주입이 원 청크와 함께 나른다.

캐시 계약: [인트로][절1]…[절k-1] 메시지 스택은 문서 순서로만 자라는 프리픽스다.
어댑터가 스택 끝과 절 프롬프트 끝에 브레이크포인트를 찍어(CompletionRequest.
cache_boundaries) 절 간에는 직전 절 몫만 증분으로 쓰고, 파트 간에는 전체를 캐시
단가로 읽는다. 스택 순서를 바꾸거나 중간을 고치면 전부 미스가 되므로, 상한 초과
시에도 오래된 절을 빼는 대신 새 절을 얹지 않는 쪽을 택한다(프리픽스 안정 우선).
"""

from __future__ import annotations

from collections.abc import Sequence

from src.clients.llm.base import Message

CUMULATIVE_INTRO = (
    "아래는 이 보고서에서 이미 완성된 앞 절들의 전문이다. 용도는 세 가지다:\n"
    "1) 중복 금지 — 앞 절에 이미 있는 문장·표·차트를 반복하지 마라. 같은 내용이 필요하면"
    ' 다시 쓰지 말고 "n.m절 참조"로 가리켜라.\n'
    "2) 수치 정합 — 앞 절이 쓴 지표를 다시 쓸 때는 같은 값을 써라. 근거 자료와 값이"
    " 다르면 앞 절의 값을 기준으로 삼고 차이를 명시하라.\n"
    "3) 서술 연결 — 앞 절의 결론 위에서 논지를 이어가라(재요약 말고 승계).\n"
    "주의: 앞 절 본문 속 (출처 n)·[n] 번호는 그 절의 번호 체계라 이 절에서는 무효다."
    " 이 절의 인용은 이 절의 근거 자료 목록 번호만 써라 — 앞 절의 출처 번호를 옮겨"
    " 적으면 잘못된 출처가 된다."
)


def prior_stack(priors: Sequence[tuple[str, str]], *, max_chars: int) -> tuple[list[Message], int]:
    """(절 라벨, 본문) 목록 → 캐시 프리픽스 메시지 스택. 반환: (메시지들, 실린 절 수).

    절 하나당 메시지 하나 — 증분 캐시의 단위다(한 덩어리로 합치면 절이 늘 때마다
    블록 내용이 바뀌어 캐시가 전부 미스). 누적이 max_chars를 넘는 지점부터는 새
    절을 얹지 않는다(컨텍스트 창 방어) — 잘렸는지는 반환된 절 수로 호출자가 안다.
    """
    msgs: list[Message] = []
    total = 0
    for label, content in priors:
        text = content.strip()
        if not text:
            continue
        if total + len(text) > max_chars:
            break
        msgs.append(Message(role="user", content=f"[앞 절 {label} 전문]\n{text}"))
        total += len(text)
    if not msgs:
        return [], 0
    return [Message(role="user", content=CUMULATIVE_INTRO), *msgs], len(msgs)
