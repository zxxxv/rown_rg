"""색인 단계 계측(indexing/timing) — lap 합산·요약 계약."""

from __future__ import annotations

from src.services.indexing.timing import StepTimer, summarize


def test_lap_records_named_steps_and_total():
    t = StepTimer()
    t.lap("parse_ms")
    t.lap("embed_ms")
    d = t.as_dict()
    assert set(d) == {"parse_ms", "embed_ms", "total_ms"}
    assert all(v >= 0 for v in d.values())
    assert d["total_ms"] >= d["parse_ms"] + d["embed_ms"] - 1  # 반올림 여유


def test_same_step_name_accumulates_across_batches():
    t = StepTimer()
    t.lap("embed_ms")
    first = t.steps["embed_ms"]
    t.lap("embed_ms")
    assert t.steps["embed_ms"] >= first


def test_summarize_sums_per_step():
    rows = [
        {"parse_ms": 100.0, "embed_ms": 5.5, "total_ms": 120.0},
        {"embed_ms": 4.5, "spans_ms": 30.0, "total_ms": 40.0},
    ]
    assert summarize(rows) == {
        "parse_ms": 100.0,
        "embed_ms": 10.0,
        "total_ms": 160.0,
        "spans_ms": 30.0,
    }
