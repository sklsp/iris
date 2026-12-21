"""Skydive bench tests -- fakes only, no Notepad and no model ever start.

The live bench drives real windows; these four tests pin the parts that must hold without a screen: nothing here may
spawn a process or touch ~/.iris, so Popen is patched to raise, wait_window/make_agent stand in for the window and
the agent, and summarize() gets hand-made rows.
"""

from __future__ import annotations

import statistics
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tools import livebench


class FakePopen:
    """Stands in for subprocess.Popen; records what was started and whether it was killed."""

    def __init__(self, args: list[str]) -> None:
        self.pid = 4242
        self.args = args
        self.killed = False

    def kill(self) -> None:
        self.killed = True


class FakeWindow:
    """Stands in for a pywinauto window wrapper."""

    def __init__(self, title: str) -> None:
        self._title = title

    def window_text(self) -> str:
        return self._title

    def set_focus(self) -> None:
        pass


def test_no_real_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bench must never start a real process; Popen is patched to blow up on the spot."""

    def no_start(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("no real process in tests")

    monkeypatch.setattr(subprocess, "Popen", no_start)  # the module livebench imports too; restored after each test
    with pytest.raises(AssertionError):
        livebench.start_notepad()


def test_confirm_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """The confirm says yes only when the question names this bench's Notepad."""
    monkeypatch.setattr(livebench, "wait_window", lambda pid, timeout=10.0: FakeWindow("Lijst - Notepad"))

    def no_start(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("no real process in tests")

    monkeypatch.setattr(subprocess, "Popen", no_start)
    win = livebench.wait_window(4242)  # the fake window above; nothing real is enumerated here
    assert win is not None
    title = str(win.window_text())
    confirm = livebench.confirm_for(title)
    assert confirm("Typ in Lijst - Notepad: melk?") is True
    assert confirm("Klik op de knop in Excel?") is False


def test_run_task_failure_still_kills_notepad(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A run whose agent raises still ends its own Notepad -- by the Popen handle it started."""
    procs: list[FakePopen] = []

    def no_start(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("no real process in tests")

    def fake_start() -> FakePopen:
        proc = FakePopen(["notepad.exe"])
        procs.append(proc)
        return proc

    class BrokenAgent:
        def handle(self, text: str) -> str | None:
            raise RuntimeError("model down")

    monkeypatch.setattr(subprocess, "Popen", no_start)  # nothing may really start; fake_start stands in
    monkeypatch.setattr(livebench, "start_notepad", fake_start)
    monkeypatch.setattr(livebench, "wait_window", lambda pid, timeout=10.0: FakeWindow("Lijst - Notepad"))
    monkeypatch.setattr(livebench, "make_agent", lambda journal, confirm: BrokenAgent())

    task: dict[str, Any] = {"name": "type", "text": "Typ in {title}: melk", "setup": "",
                            "check": lambda answer, pid, new: False}
    rows = livebench.run_task(task, tmp_path / "journal.jsonl", runs=1)

    assert len(rows) == 1
    assert rows[0]["passed"] is False
    assert "model down" in str(rows[0].get("error"))
    assert procs and procs[0].killed is True and procs[0].args == ["notepad.exe"]


def test_summarize_medians_and_passes() -> None:
    """One entry per task: median seconds, median model calls and passes out of N."""
    rows = [{"task": "type", "seconds": s, "model_calls": c, "tool_calls": 1, "passed": p}
            for s, c, p in [(1.0, 2, True), (3.0, 4, False), (2.0, 6, True)]]
    summary = livebench.summarize(rows)

    assert len(summary) == 1
    entry = summary[0]
    assert entry["task"] == "type"
    assert entry["median_s"] == statistics.median([1.0, 2.0, 3.0])
    assert entry["median_model_calls"] == statistics.median([2, 4, 6])
    assert entry["passed"] == 2
    assert entry["runs"] == 3
