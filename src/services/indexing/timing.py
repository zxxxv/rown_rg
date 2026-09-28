"""색인 단계 계측 — 자료 하나가 파싱·청킹·임베딩·저장·대목 벡터·용어 채굴에 각각
몇 ms를 썼는지 한 줄로 남긴다.

왜 필요한가. 2026-09-18 운영 런의 색인이 2시간 39분이었는데(수집 7분·작성 66분),
로그에는 자료당 총 소요(elapsed_ms) 하나뿐이라 그 안에서 무엇이 느린지 알 수 없었다
— 26분짜리 공백의 정체를 사후 추론으로만 짚어야 했다. 단계별 값이 있어야 병렬화·
백그라운드 이관의 효과를 잴 수 있다.

계약: ``StepTimer.lap(name)``은 직전 lap 이후 경과를 그 이름으로 적는다. 같은 이름을
두 번 부르면 합산한다(배치 루프). ``as_dict()``는 로그·메타에 그대로 싣는 평평한 dict.
"""

from __future__ import annotations

import time


class StepTimer:
    def __init__(self) -> None:
        self._start = time.perf_counter()
        self._last = self._start
        self.steps: dict[str, float] = {}

    def lap(self, name: str) -> float:
        now = time.perf_counter()
        ms = (now - self._last) * 1000
        self._last = now
        self.steps[name] = round(self.steps.get(name, 0.0) + ms, 1)
        return ms

    def total_ms(self) -> float:
        return round((time.perf_counter() - self._start) * 1000, 1)

    def as_dict(self) -> dict[str, float]:
        return {**self.steps, "total_ms": self.total_ms()}


def summarize(timings: list[dict[str, float]]) -> dict[str, float]:
    """자료별 단계 시간을 단계별 합계로 — 색인 단계 끝의 요약 로그용."""
    out: dict[str, float] = {}
    for t in timings:
        for k, v in t.items():
            out[k] = round(out.get(k, 0.0) + float(v or 0), 1)
    return out
