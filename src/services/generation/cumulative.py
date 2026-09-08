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

import re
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
    "주의: 앞 절 본문의 출처 표기는 (자료 Gn) 꼴의 보고서 전역 자료 번호로 바꿔 실었다."
    " 앞 절 내용을 다시 쓸 때는 그 (자료 Gn) 표기를 그대로 옮겨 적어라 — 이 절의 근거"
    " 목록 번호로 바꿔 달지 마라. 이 절 자신의 근거 자료를 인용할 때만 (출처 n)을 쓴다."
)

_LOCAL_MARK_RE = re.compile(r"\(출처\s*([0-9,\s]+)\)|\[(\d+)\]")
GLOBAL_TAG_RE = re.compile(r"\(자료\s*G(\d+)(?:\s*,\s*G(\d+))*\)")


def inherit_markers(text: str, pool_chunk_ids: list[str], chunk_to_global: dict) -> str:
    """스택에 싣는 앞 절 본문의 로컬 마커 → 전역 자료 태그(마커 상속, 2026-09-08).

    설계서(9/1 품질 원천차단) 계약: 앞 절을 넘길 때 문장↔원 청크 매핑을 동봉해 받아
    쓴 문장이 원 마커를 물려받는다. E4 실측: 이 동봉 없이 "번호 무효" 선언만 하자
    작성기가 3.3의 로컬 "(출처 4)"를 4.1로 그대로 옮겨 7줄이 통째 오귀속됐다(4.1의
    4번은 다른 자료). 로컬 n = 근거팩 n번째 → 자료 전역 번호 g로 바꿔 "(자료 Gg)"로
    실으면 베껴도 정답이고, 조립이 태그를 (출처 g)로 되돌린다. 매핑 없는 번호는 뗀다.
    """
    from uuid import UUID as _UUID

    def _global(n: int) -> int | None:
        if 1 <= n <= len(pool_chunk_ids):
            try:
                return chunk_to_global.get(_UUID(pool_chunk_ids[n - 1]))
            except (ValueError, TypeError):
                return None
        return None

    def _sub(m: re.Match) -> str:
        nums = [int(x) for x in re.findall(r"\d+", m.group(1) or m.group(2))]
        gs = list(dict.fromkeys(g for g in (_global(n) for n in nums) if g is not None))
        return "(자료 " + ", ".join(f"G{g}" for g in gs) + ")" if gs else ""

    return _LOCAL_MARK_RE.sub(_sub, text)


def tag_global_markers(text: str) -> str:
    """이미 **전역 번호**인 본문의 마커를 변환 없이 자료 태그로 씌운다(재작성 스택용).

    작성 루프의 스택은 "이번 실행에서 쓴 절"을 전제하므로 inherit_markers가 로컬 n을
    근거팩 n번째로 읽는다. 그런데 절 재작성은 **조립을 지난 본문**을 앞 절로 싣는다 —
    그 번호는 이미 출처장 전역 번호라, 로컬로 읽으면 풀 안이면 다른 자료로 바뀌고 풀
    밖이면 마커가 통째로 지워진다(2026-09-08 일원화 점검에서 발견). 전역은 그대로
    태그만 씌우면 되고, 조립의 _tags_to_markers가 (출처 g)로 되돌린다.
    """

    def _sub(m: re.Match) -> str:
        nums = list(dict.fromkeys(int(x) for x in re.findall(r"\d+", m.group(1) or m.group(2))))
        return "(자료 " + ", ".join(f"G{n}" for n in nums) + ")" if nums else ""

    return _LOCAL_MARK_RE.sub(_sub, text)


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


def far_digest(prior_titles: Sequence[tuple[str, str, str]]) -> str:
    """하이브리드 창의 먼 절 요지 블록 — 전문 대신 제목·다룬 것 한 줄(E3, 2026-09-07).

    순수 탈락(E2)의 비용이 실증됐다: 4.2가 탈락한 1.1·1.2를 못 본 채 같은 근거를
    다시 쓰며 출처가 뒤바뀌었다(정독 critical). 전문이 예산에 안 들어가는 절도
    "무엇을 다뤘고 무엇을 확정했나"는 알려야 중복 회피·참조 접속이 성립한다.
    내용은 S노트와 같은 결정적 재료(제목 + 브리프 owns/establishes)만 — LLM 요약 금지.
    """
    if not prior_titles:
        return ""
    lines = []
    for label, title, digest in prior_titles:
        line = f"- {label} {title}"
        if digest:
            line += f" — {digest}"
        lines.append(line)
    return (
        "다음 앞 절들은 분량 관계로 전문 대신 요지만 싣는다 — 이 절들이 이미 다룬"
        ' 토픽을 다시 서술하지 말고, 필요하면 "(해당 절 참조)"로 접속하라:\n' + "\n".join(lines)
    )


# 부정 목록 회피 판단이 본문에 노출된 교정 메모(E2 정독 실측 6건, 단일 최대 감점원).
# 자기회귀 생성은 이미 쓴 토큰을 지울 수 없어 중간 교정이 주석으로 남는다 —
# "(출처 7 미해당 — 출처 9 기준 서술은 아래 항목 참조)" 류. 출처 언급 + 회피 어휘가
# 같은 괄호에 있어야만 잡는다(정밀 우선 — 남는 건 세정 검출층이 표시한다).
_AVOIDANCE_MEMO_RE = re.compile(
    r"\([^()]{0,120}?출처[^()]{0,120}?(?:미해당|미포함|해당하지\s*않|아님)[^()]{0,160}?\)"
)


# 부정 목록 회피 '행동'의 비문(E3 정독 7곳): 소개 표기를 다시 소개하지 않으려다
# "이외에도 또한 보에스타핀" 같은 이중 접속을 얹고, 표 셀 선두에까지 "이외에도"를
# 넣었다. 회피 메모(E2)를 막자 형태만 바꿔 이동한 병리 — 근본은 목록 지시를 좁히는
# 것이고(괄호 병기 재소개만 금지), 이 후처리는 잔존분 안전망이다.
_CONJ = r"(?:이외에도|그 외에도|또한|아울러)"
_DOUBLE_CONJ_RE = re.compile(_CONJ + r"\s+" + _CONJ + r"\s+")
_CELL_LEAD_CONJ_RE = re.compile(r"\|\s*(?:이외에도|그 외에도|또한|아울러)\s+")


def tidy_conjunctions(text: str) -> tuple[str, int]:
    """이중 접속·표 셀 선두 접속사를 걷어낸다 → (본문, 교정 수)."""
    out, n1 = _DOUBLE_CONJ_RE.subn("또한 ", text)
    out, n2 = _CELL_LEAD_CONJ_RE.subn("| ", out)
    return out, n1 + n2


FOLDED_SOURCE_RULE = (
    "요지만 받은 앞 절({labels})의 내용을 다시 서술할 때는 출처 번호를 새로 달지 말고"
    ' "(해당 절 참조)"로만 표기하라 — 그 절의 원 자료가 이 절의 근거 목록에 없을 수'
    " 있어, 번호를 붙이면 엉뚱한 자료에 귀속된다."
)


def strip_avoidance_memos(text: str) -> tuple[str, list[str]]:
    """교정 메모 괄호를 걷어낸다 → (본문, 지운 실물 목록).

    주장·근거가 아닌 모델의 메타 발화라 괄호째 제거해도 문장은 원래 의도로 남는다.
    지운 실물은 호출자가 meta로 노출한다(조용한 삭제 금지 계약 — citation_repair의
    repair_log와 같은 원칙).
    """
    removed = _AVOIDANCE_MEMO_RE.findall(text)
    if not removed:
        return text, []
    out = _AVOIDANCE_MEMO_RE.sub("", text)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out, removed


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
