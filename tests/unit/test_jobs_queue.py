"""부분 작업 대기열 - 도는 중에 들어온 요청은 거절이 아니라 뒤에 붙는다(2026-09-15).

빈 절의 'AI로 이 절 작성'이 돌고 있던 묶음에 밀려 "다른 재작성이 진행 중"으로 튕겼고,
사람은 "안 써"로 읽었다. 본문은 take()로 대기열을 비우므로 나중에 붙은 대상도 순서대로 처리된다.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

from src.services import jobs


async def test_enqueue_appends_and_body_drains_in_order():
    pid = uuid4()
    a, b, c = uuid4(), uuid4(), uuid4()
    seen: list = []
    gate = asyncio.Event()

    async def body(job: jobs.JobState) -> None:
        while (item := job.take()) is not None:
            seen.append(item)
            job.done += 1
            if item == a:
                await gate.wait()  # 첫 절을 '쓰는 중'에 두 번째 요청이 들어온다

    job = jobs.start_job(pid, "k", body, total=1, queue=[a])
    assert job is not None
    await asyncio.sleep(0)
    assert job.current_item == a
    # 도는 중 요청: 이미 처리 중인 a는 빼고 b·c만 붙는다
    assert jobs.enqueue(pid, "k", [a, b, c]) == 2
    assert job.total == 3 and job.as_dict()["queue"] == [str(b), str(c)]
    gate.set()
    for _ in range(20):
        await asyncio.sleep(0)
        if not job.running:
            break
    assert seen == [a, b, c]
    assert job.done == 3 and job.running is False
    jobs.clear_job(pid, "k")


async def test_enqueue_without_running_job_is_zero():
    pid = uuid4()
    assert jobs.enqueue(pid, "k", [uuid4()]) == 0
    assert jobs.get_job(pid, "k") is None
