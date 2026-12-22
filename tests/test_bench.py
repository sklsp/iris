"""Tests for tools/bench.py: the screenshot and reflex measurements it makes."""

import json
import os

from iris import desktop
from tools import bench


class _FakeTime:
    """Hands out a fixed sequence of clock readings, one per call."""

    def __init__(self, ticks):
        self.ticks = ticks

    def perf_counter(self):
        return next(self.ticks)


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
