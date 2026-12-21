"""Tests for tools/bench.py: the screenshot measurement it makes of this screen."""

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
