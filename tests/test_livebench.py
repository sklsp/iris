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


def test_main_copies_the_users_config_into_a_fresh_scratch_folder(monkeypatch: pytest.MonkeyPatch,
                                                                    tmp_path: Path, capsys: pytest.CaptureFixture[str]
                                                                    ) -> None:
    """The scratch .iris folder does not exist yet when main copies config.toml in: the first real run crashed there."""
    import os

    real = tmp_path / "config.toml"
    real.write_text('name = "Test"\n', encoding="utf-8")
    monkeypatch.setattr(os, "environ", {**os.environ, "IRIS_CONFIG": str(real)})  # restored after the test
    copied: list[str] = []

    def run_task(task: dict[str, Any], journal: Path, runs: int) -> list[dict[str, Any]]:
        copied.append(Path(os.environ["IRIS_CONFIG"]).read_text(encoding="utf-8"))  # the copy is there during the run
        return []

    monkeypatch.setattr(livebench, "run_task", run_task)
    monkeypatch.setattr(livebench, "TASKS", [{"name": "only"}])
    assert livebench.main(["--repeat", "1", "--json"]) == 0
    assert copied == ['name = "Test"\n']
    assert capsys.readouterr().out.strip() == "[]"


def test_every_task_check_takes_answer_pid_and_journal_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    """run_task calls every check as check(answer, pid, new_lines); the clock check once took only the answer and
    failed every real run with a TypeError."""
    monkeypatch.setattr(livebench, "edit_value", lambda pid: "hallo wereld melk eieren brood")
    results = {t["name"]: t["check"]("Het is 05:03. appels", 4242, []) for t in livebench.TASKS}
    assert results == {"type": True, "read": True, "replace": False, "scroll": True, "clock": True,
                       "front_read": True, "front_type": True}


def test_make_agent_is_the_voice_setup_with_context_and_no_watch(monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path) -> None:
    import iris.agent
    import iris.llm

    made: dict[str, Any] = {}

    def fake_agent(llm: Any, confirm: Any, journal: Any, **kw: Any) -> str:
        made.update(kw)
        return "agent"

    monkeypatch.setattr(iris.agent, "Agent", fake_agent)
    monkeypatch.setattr(iris.llm, "LMStudio", lambda: "llm")
    assert livebench.make_agent(tmp_path / "j.jsonl", lambda q: False) == "agent"
    assert made == {"watch": None, "context": True}


def test_only_runs_the_named_tasks(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ran: list[str] = []

    def run_task(task: dict[str, Any], journal: Path, runs: int) -> list[dict[str, Any]]:
        ran.append(str(task["name"]))
        return []

    monkeypatch.setattr(livebench, "run_task", run_task)
    import os

    monkeypatch.setattr(os, "environ", dict(os.environ))  # main pops IRIS_OVERLAY; the copy is thrown away after
    monkeypatch.setattr(livebench, "scratch_env", lambda home: {})
    assert livebench.main(["--only", "clock", "--only", "front_type", "--json"]) == 0
    assert ran == ["clock", "front_type"]  # in task order, nothing else
    with pytest.raises(SystemExit):
        livebench.main(["--only", "no_such_task"])  # argparse refuses a name that is no task
    capsys.readouterr()


def test_pid_windows_keeps_the_titled_windows_of_that_process(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    import iris.tools

    class Win:
        def __init__(self, handle: int, title: str) -> None:
            self.handle, self.title = handle, title

        def window_text(self) -> str:
            return self.title

    owners = {1: 4242, 2: 4242, 3: 7}  # handle -> process, like GetWindowThreadProcessId writes it

    class User32:
        def GetWindowThreadProcessId(self, hwnd: int, pointer: Any) -> int:
            ctypes.cast(pointer, ctypes.POINTER(ctypes.c_ulong)).contents.value = owners[hwnd]
            return 1

    monkeypatch.setattr(ctypes, "windll", type("W", (), {"user32": User32()})())
    monkeypatch.setattr(iris.tools, "_windows", lambda: [Win(1, "Naamloos - Kladblok"), Win(2, " "), Win(3, "Word")])
    assert [w.title for w in livebench._pid_windows(4242)] == ["Naamloos - Kladblok"]
