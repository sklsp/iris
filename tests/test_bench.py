"""Tests for tools/bench.py: the screenshot, reflex, prefetch and cancel measurements it makes."""

import json
import os
import threading

from iris import desktop
from tools import bench


class _FakeTime:
    """Hands out a fixed sequence of clock readings, one per call; sleeps are recorded, never taken."""

    def __init__(self, ticks):
        self.ticks = ticks
        self.slept = []

    def perf_counter(self):
        return next(self.ticks)

    def sleep(self, seconds):
        self.slept.append(seconds)


def _fake_timer_class(delays):
    """A threading.Timer stand-in for the cancel_speed tests: records each delay and fires immediately on start(),
    so no real thread runs here and the fake clock's ticks stay in order."""

    class FakeTimer:
        def __init__(self, seconds, fn):
            delays.append(seconds)
            self.fn = fn

        def start(self):
            self.fn()  # fire inline: cancel_now marks its tick, then sets -- exactly the real Timer's order

        def cancel(self):
            pass  # the fake timer is never still armed when chat finishes

    return FakeTimer


def test_screen_capture_reports_the_median_of_five_captures(tmp_path, monkeypatch):
    seen = []

    def fake_area(window):
        seen.append(window)
        return (0, 0, 1920, 1080)

    monkeypatch.setattr(desktop, "_area", fake_area)
    monkeypatch.setattr(desktop, "_capture", lambda area: b"PNG")
    # Five captures of 300, 100, 200, 900 and 400 ms; the median is 300, not the mean, which would be 380.
    ticks = [0.0, 0.3, 0.0, 0.1, 0.0, 0.2, 0.0, 0.9, 0.0, 0.4]
    monkeypatch.setattr(bench, "time", _FakeTime(iter(ticks)))

    assert bench.screen_capture(tmp_path) == {"median_ms": 300.0, "png_bytes": 3}
    assert seen == [""] * 5  # five captures of the whole screen


def test_screen_capture_says_none_when_a_capture_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "_area", lambda window: (0, 0, 1920, 1080))
    monkeypatch.setattr(desktop, "_capture", lambda area: b"")
    assert bench.screen_capture(tmp_path) == {"median_ms": None}


def test_reflex_answers_pauze_without_the_model_and_reports_a_median(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(os.environ))  # reflex() points every Iris file into the scratch home
    # Two warm-up calls of any length, then five of 300, 100, 200, 900 and 400 ms; the median is 300.
    ticks = [0.0, 0.7, 0.0, 0.6, 0.0, 0.3, 0.0, 0.1, 0.0, 0.2, 0.0, 0.9, 0.0, 0.4]
    monkeypatch.setattr(bench, "time", _FakeTime(iter(ticks)))

    assert bench.reflex(tmp_path, calls=5, warm=2) == {"median_ms": 300.0, "calls": 5}


def test_reflex_runs_the_dry_media_key_and_journals_one_answer_per_request(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.setattr(bench, "time", _FakeTime(iter([0.0, 0.3] * 7)))

    bench.reflex(tmp_path, calls=5, warm=2)
    lines = (tmp_path / ".iris" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line)["event"] for line in lines]
    assert events[:6] == ["request", "reflex", "tool", "tool_timing", "answer", "timing"]
    assert events.count("reflex") == 7 and events.count("answer") == 7


def test_reflex_warms_up_twenty_then_reports_two_hundred_calls(tmp_path, monkeypatch):
    # Default run: twenty warm-ups plus two hundred measured calls, each two ticks of a 0.25 s clock.
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.setattr(bench, "time", _FakeTime(iter([0.0, 0.25] * 220)))

    assert bench.reflex(tmp_path) == {"median_ms": 250.0, "calls": 200}


def test_prefetch_saving_reports_both_medians_with_the_hit_smaller(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(os.environ))  # prefetch_saving() points every Iris file into scratch

    t = _FakeTime(iter([0.0, 0.15] * 10 + [0.0, 0.4] * 10))  # ten hits that wait out 150 ms of thought left...
    monkeypatch.setattr(bench, "time", t)                    # ...then ten direct runs paying the full 400 ms

    out = bench.prefetch_saving(tmp_path)
    assert set(out) == {"prefetched_median_ms", "direct_median_ms"}  # exactly the two numbers the JSON reports
    assert out["prefetched_median_ms"] < out["direct_median_ms"]     # with a head start handle waits out less thought
    assert out == {"prefetched_median_ms": 150.0, "direct_median_ms": 400.0}
    # The fake model thinks once per chat call: ten in prefetch threads, ten more when no prefetch is there to reuse;
    # a hit never pays for a second thought of its own, and each of the ten hits takes one head start.
    assert t.slept.count(bench.THINK_S) == 20 and t.slept.count(bench.HEAD_START_S) == 10


def test_cancel_speed_reports_the_median_from_setting_cancel_to_return(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(os.environ))  # cancel_speed() points every Iris file into scratch
    delays: list[float] = []
    monkeypatch.setattr(threading, "Timer", _fake_timer_class(delays))
    # Ten runs of 500, 100, 300, 200, 400, 150, 350, 250, 100 and 300 ms from mark to return; the median is 275.
    durations = [0.5, 0.1, 0.3, 0.2, 0.4, 0.15, 0.35, 0.25, 0.1, 0.3]
    pairs = []
    for i, d in enumerate(durations):  # each run: the mark tick from cancel_now, then the return tick
        pairs += [float(i), float(i) + d]
    monkeypatch.setattr(bench, "time", _FakeTime(iter(pairs)))

    out = bench.cancel_speed(tmp_path)
    assert set(out) == {"cancel_to_return_median_ms"}  # exactly the number the JSON reports
    assert out == {"cancel_to_return_median_ms": 275.0}


def test_cancel_speed_cancels_each_call_and_never_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(os.environ))
    delays: list[float] = []
    monkeypatch.setattr(threading, "Timer", _fake_timer_class(delays))
    t = _FakeTime(iter([0.0, 0.25] * 10))  # ten runs of 250 ms from cancel to return
    monkeypatch.setattr(bench, "time", t)

    out = bench.cancel_speed(tmp_path)

    assert out == {"cancel_to_return_median_ms": 250.0}
    assert delays == [bench.CANCEL_AT_S] * 10       # every run armed its cancel CANCEL_AT_S into the call
    assert t.slept.count(bench.THINK_S) == 10       # and the fake model still started thinking ten times
    lines = (tmp_path / ".iris" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line)["event"] for line in lines]
    assert events.count("cancelled") == 10 and "answer" not in events  # each run ended cancelled, never answered
