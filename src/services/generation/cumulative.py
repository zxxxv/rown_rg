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

# 스택 예산용 보수 환산율(토큰/자). E1 실측은 0.98~1.03(근거 수 동일 절 간 비교,
# 표 최다 절 포함) — 여유 12%를 얹는다. 정확한 카운트는 provider 토크나이저 없이는
# 불가하므로 이 비율은 예산 방어용이고, 창 정책(E2 뒤 구현)에서 실카운트로 격상 예정.
TOKENS_PER_CHAR = 1.15


def stack_char_budget(*, window_tokens: int, reserved_output_tokens: int, fixed_chars: int) -> int:
    """이번 콜의 스택에 허용되는 문자 예산 — 창 − 출력 몫 − 실제 고정 입력.

    정적 캡의 결함 둘을 고친다(2026-09-07 검토): ①옛 기본값(16만 자)은 창 자체를
    넘어 캡이 장식이었다 — 재시도가 출력 상한을 2배로 넓히는 콜에서 400이 살아
    있었다(E1 4.2절 실측 여유 1.4만 토큰뿐). ②고정 입력은 근거 수에 따라 25~35k
    토큰으로 흔들리므로, 최악값을 상시 지불하는 정적 캡은 근거 적은 절에서 스택
    한 절치를 그냥 버린다 — 콜마다 실제 고정 입력으로 계산한다.
    """
    budget = window_tokens - reserved_output_tokens - int(fixed_chars * TOKENS_PER_CHAR)
    return max(0, int(budget / TOKENS_PER_CHAR))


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


def handoff_note(prior_titles: Sequence[tuple[str, str, str]]) -> str:
    """순차 승계 지시(실험 S) — 앞 절 '제목·다룬 것 목록'과 승계 선언 지시, 본문 전문 0자.

    E팔 실측의 분해: 전문을 보여주면 모델이 참조 대신 재서술한다(시그니처 문장 4~5회
    재등장). 반면 승계 뼈대(서두 "n절의 X를 받아"·말미 "m절로 넘긴다", 15회 vs 3회)는
    전문이 아니라 '앞 절이 실제로 완성돼 있다 + 선언하라는 지시'에서 나왔을 가능성이
    크다 — 이 노트가 그 가설의 실험체다. 값은 종전대로 사실 대장 주입이 나른다.

    셋째 원소(digest)는 그 절이 다룬 토픽·세워 넘긴 결론 한 줄 — 설계 브리프의 절별
    계획(owns/establishes)에서 결정적으로 조립된 것만 받는다(LLM 재가공 금지 계약:
    요약을 거친 서술은 수치가 출처를 잃는다 — 2026-08-06 실측 무근거 +39%). 빈 문자열
    이면 제목만 싣는다.
    """
    if not prior_titles:
        return ""
    lines = []
    for label, title, digest in prior_titles:
        line = f"- {label} {title}"
        if digest:
            line += f" — {digest}"
        lines.append(line)
    listing = "\n".join(lines)
    return (
        f"이 절보다 앞선 절들은 이미 완성되어 있다:\n{listing}\n"
        "서두에 이 절이 어느 절의 어떤 결론을 이어받아 출발하는지 한 문장으로 선언하고"
        " 전개하라. 배선된 앞 절의 확정값은 '앞 절에서 확정된 값' 블록으로 주입된다 —"
        " 그 값과 결론 위에서 쓰되, 앞 절이 이미 다룬 배경·개요·세부를 다시 서술하지"
        ' 말고 필요하면 "(n.m절 참조)" 한 문장으로 접속하라.\n'
        "말미에는 이 절이 확정해 뒤 절에 넘기는 결론을 명시적으로 정리하라."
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
