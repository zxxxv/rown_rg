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
단가로 읽는다. 스택 순서를 바꾸거나 중간을 고치면 전부 미스가 된다. 예산 초과의
비상 경로는 최고참 절 탈락(prior_stack) — 캐시보다 인접 절 보존이 우선이다.
"""

from __future__ import annotations

from collections.abc import Sequence

from src.clients.llm.base import Message

# 환산율(토큰/자)은 용도별로 가른다(2026-09-07 검토: 스택 전용 실측을 고정 입력에
# 곱하면 예산을 헛깎는다). 스택 = 한글 산문 위주, E1 실측 0.98~1.03(근거 수 동일 절
# 간 비교, 표 최다 절 포함 — "표가 비율을 올린다" 가설은 데이터로 기각). 고정 입력
# (시스템+근거팩+지시)은 조립 시점에 문자만 실측 가능해 역산 근사(~1.1)를 쓴다 —
# E2 계측(콜별 실입력 기록)이 이 근사를 실측으로 교체할 예정.
STACK_TOKENS_PER_CHAR = 1.08
FIXED_TOKENS_PER_CHAR = 1.10
# 예산 계산의 평탄 여유 — 파트 지시·부정 목록 등 추정 밖 잔여분.
BUDGET_MARGIN_TOKENS = 4_000

# 출력 예약의 하한·상한. 32k(재시도 확장 최대치)를 상시 예약하는 건 필요량과 무관한
# 과예약이었다(2026-09-07 검토: 그 상수 탓에 E1 4.2절 스택이 예산을 넘어 캡이 주행
# 경로에서 발화 — ① 부정 목록 단독 측정 설계를 오염). 하한 20k는 첫 시도 출력
# 상한(16k)+여유, 재시도 확장의 400 방어는 split_writer가 실측 사용량으로 따로 진다.
MIN_RESERVED_OUTPUT_TOKENS = 20_000
MAX_RESERVED_OUTPUT_TOKENS = 32_000


def reserved_output_tokens(part_goal_chars: int) -> int:
    """이번 절 파트 하나의 출력 예약 — 필요 추정 × 1.5를 하한 20k·상한 32k로 클램프."""
    est = int(part_goal_chars * STACK_TOKENS_PER_CHAR * 1.5)
    return min(MAX_RESERVED_OUTPUT_TOKENS, max(MIN_RESERVED_OUTPUT_TOKENS, est))


def stack_char_budget(*, window_tokens: int, reserved_output_tokens: int, fixed_chars: int) -> int:
    """이번 콜의 스택에 허용되는 문자 예산 — 창 − 출력 예약 − 실제 고정 입력 − 여유.

    정적 캡의 결함 둘을 고친다(2026-09-07 검토): ①옛 기본값(16만 자)은 창 자체를
    넘어 캡이 장식이었다 — 재시도가 출력 상한을 2배로 넓히는 콜에서 400이 살아
    있었다(E1 4.2절 실측 여유 1.4만 토큰뿐). ②고정 입력은 근거 수에 따라 25~60k
    토큰으로 흔들리므로, 최악값을 상시 지불하는 정적 캡은 근거 적은 절에서 스택
    한 절치를 그냥 버린다 — 콜마다 실제 고정 입력으로 계산한다.
    """
    budget = (
        window_tokens
        - reserved_output_tokens
        - BUDGET_MARGIN_TOKENS
        - int(fixed_chars * FIXED_TOKENS_PER_CHAR)
    )
    return max(0, int(budget / STACK_TOKENS_PER_CHAR))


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


def prior_stack(
    priors: Sequence[tuple[str, str]], *, max_chars: int
) -> tuple[list[Message], int, list[str]]:
    """(절 라벨, 본문) 목록 → 캐시 프리픽스 메시지 스택. 반환: (메시지들, 실린 절 수, 탈락 라벨).

    절 하나당 메시지 하나 — 증분 캐시의 단위다(한 덩어리로 합치면 절이 늘 때마다
    블록 내용이 바뀌어 캐시가 전부 미스). 예산 초과 시엔 **가장 오래된 절부터
    통째로 뺀다**(최신 우선 적재) — 옛 정책(새 절을 안 얹음)은 캐시 프리픽스는
    지키지만 재서술·연결 위험이 집중되는 인접 절을 잃는 형태라, 창 정책(다이제스트
    강등) 구현 전의 비상 경로로는 인접 보존이 우선이다(2026-09-07 검토). 탈락이
    나면 캐시가 그 지점에서 깨지는 건 감수하고, 호출자는 탈락 라벨을 큰 소리로
    남긴다 — E2 판정의 전제 조건(캡 발화 여부)이 이 기록이다.
    """
    kept: list[tuple[str, str]] = []
    dropped: list[str] = []
    total = 0
    ordered = [(label, content.strip()) for label, content in priors if content.strip()]
    for i in range(len(ordered) - 1, -1, -1):  # 최신(인접) 우선 적재
        label, text = ordered[i]
        if total + len(text) > max_chars:
            # 안 들어가는 절부터 그 앞 전부 탈락 — 더 오래된 작은 절만 골라 넣으면
            # 인접 우선이 뒤집힌 구멍 난 스택이 된다.
            dropped = [lab for lab, _ in ordered[: i + 1]]
            break
        kept.append((label, text))
        total += len(text)
    if not kept:
        return [], 0, dropped
    kept.reverse()  # 문서 순서로 복원
    msgs = [Message(role="user", content=f"[앞 절 {label} 전문]\n{text}") for label, text in kept]
    return [Message(role="user", content=CUMULATIVE_INTRO), *msgs], len(kept), dropped
