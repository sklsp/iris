"""Skydive bench: Iris on real tasks with the real model and the real tools -- for the operator only.

    python tools/livebench.py             # one line per task, medians over 3 runs each
    python tools/livebench.py --json      # the same summary as JSON
    python tools/livebench.py --repeat 5  # five runs per task
    python tools/livebench.py --only front_read --only front_type   # just these tasks

Seven tasks in Dutch (type into Notepad, read what is in it, replace its text, scroll it down, ask what time it is,
and read or type in "this window", which only works because Iris knows the window in front), each on a
notepad.exe this bench starts itself: the run waits up to ten seconds for that pid's window through
pywinauto, builds the request with the window's real title, asks Iris through a real Agent (the model your
IRIS_LLM_URL or config.toml names -- unlike tools/bench.py nothing here kills the LLM), reads the request's timing
line out of one scratch journal under <scratch>/journal.jsonl, checks the result, and then ends that Notepad with
its own Popen object -- never by name. The confirm callback says yes only when the question names this bench's
Notepad; a question about any other window is answered no.

All Iris files (journal, skills, settings) go to a temp dir like tools/bench.py does, so ~/.iris stays untouched;
your config.toml is copied in first so the model server your normal Iris uses still answers. That and the live model
are why this script never runs in tests or CI: tests/test_livebench.py works with fakes only and starts no process.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any


def scratch_env(home: Path) -> dict[str, str]:
    """Points every Iris file into `home`, like tools/bench.py's -- but the model URL is left alone (no closed port):
    the real model answers. main() copies your config.toml in first so it still finds your server."""
    env: dict[str, str] = {"HOME": str(home), "USERPROFILE": str(home), "PYTHONUTF8": "1",  # Dutch text, any console
                           "IRIS_BROWSER_PROFILE": str(home / "no-browser"),
                           "IRIS_START_MENU": str(home / "start-menu"), "IRIS_CHIME": "0"}
    for var, name in (("IRIS_CONFIG", "config.toml"), ("IRIS_JOURNAL", "journal.jsonl"), ("IRIS_SKILLS", "skills"),
                      ("IRIS_SETTINGS", "settings.json"), ("IRIS_NOTES", "notes.md"),
                      ("IRIS_REMINDERS", "reminders.json"), ("IRIS_QUEUE", "queue.json"),
                      ("IRIS_TRASH_DIR", "trash")):
        env[var] = str(home / ".iris" / name)
    return env  # IRIS_OVERLAY is popped by main(): the overlay is a screen thing, this bench has no screen loop


def _pid_windows(pid: int) -> list[Any]:
    """That pid's titled top-level windows, found the way Iris finds windows (EnumWindows, not a UIA walk of every
    window, which took 1.4 s a poll on a PC with a slow app open)."""
    import ctypes

    from iris.tools import _windows

    out = []
    for w in _windows():
        owner = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(w.handle, ctypes.byref(owner))
        if owner.value == pid and (w.window_text() or "").strip():
            out.append(w)
    return out


def edit_value(pid: int) -> str:
    """The text of the first Edit control in that pid's window ('' when there is none), read like iris/tools.py does."""
    wins = _pid_windows(pid)
    if not wins:
        return ""
    for c in wins[0].descendants():
        if c.element_info.control_type == "Edit":
            try:
                return str(c.iface_value.CurrentValue or "")
            except Exception:  # controls without the Value pattern fall back to their text, as _value does
                return str(c.window_text())
    return ""


def wait_window(pid: int, timeout: float = 10.0) -> Any | None:
    """The first top-level window of that pid with a title (None after `timeout` seconds); polls every 0.25 s."""
    deadline = time.monotonic() + timeout
    while True:
        wins = _pid_windows(pid)
        if wins:
            return wins[0]
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.25)


def start_notepad() -> subprocess.Popen[bytes]:
    """A fresh notepad.exe; the caller ends the process through this handle only, never by name."""
    return subprocess.Popen(["notepad.exe"])


def type_into(pid: int, text: str) -> bool:
    """Type `text` into the window's Edit control (the read task's list is typed this way); False without a window."""
    win = wait_window(pid)
    if win is None:
        return False
    win.set_focus()
    edits = [c for c in win.descendants() if c.element_info.control_type == "Edit"]
    target = edits[0] if edits else win
    keys = re.sub(r"([{}+^%~()])", r"{\1}", text)  # pywinauto syntax, the same escape iris/tools.py uses
    target.type_keys(keys, with_spaces=True, pause=0.01)
    return True


def confirm_for(title: str) -> Callable[[str], bool]:
    """Says yes only when the question names this bench's Notepad; any other window is answered no."""

    def confirm(question: str) -> bool:
        return title in question

    return confirm


def make_agent(journal: Path, confirm: Callable[[str], bool]) -> Any:
    """The real voice setup: the configured model, the real tools and the window-in-front context, but no watch
    (the bench drives the screen itself); only this bench's confirm applies."""
    from iris.agent import Agent, Journal
    from iris.llm import LMStudio

    return Agent(LMStudio(), confirm, Journal(journal), watch=None, context=True)


def _new_lines(journal: Path, offset: int) -> list[dict[str, Any]]:
    """The journal entries written since `offset` bytes in; a missing or half-written file yields nothing."""
    if not journal.exists():
        return []
    out: list[dict[str, Any]] = []
    with journal.open("r", encoding="utf-8") as f:
        f.seek(offset)
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:  # a torn last write is not this run's business
                continue
            if isinstance(entry, dict):
                out.append(entry)
    return out


def _has_time(answer: str | None) -> bool:
    """The clock task passes when the answer carries an HH:MM somewhere."""
    return re.search(r"\b\d{1,2}:\d{2}\b", answer or "") is not None


def _no_errors(new_lines: list[dict[str, Any]]) -> bool:
    """The scroll task has nothing to check in the text; a clean journal -- no llm_error and no failed tool -- is it."""
    return not any(e.get("event") == "llm_error" or e.get("outcome") == "error" for e in new_lines)


TASKS: list[dict[str, Any]] = [
    {"name": "type", "text": "Typ in {title}: boodschappen melk eieren brood", "setup": "",
     "check": lambda answer, pid, _new: "melk eieren brood" in edit_value(pid)},
    {"name": "read", "text": "Wat staat er in {title}?", "setup": "lijstje: appels peren",
     "check": lambda answer, _pid, _new: "appels" in (answer or "").lower()},
    {"name": "replace", "text": "Vervang alle tekst in {title} door: hallo wereld", "setup": "",
     "check": lambda answer, pid, _new: edit_value(pid) == "hallo wereld"},
    # the scroll task needs the Notepad in the foreground; run_task focuses it before asking
    {"name": "scroll", "text": "scroll naar beneden", "setup": "", "check": lambda answer, pid, new: _no_errors(new)},
    {"name": "clock", "text": "hoe laat is het", "setup": "",
     "check": lambda answer, _pid, _new: _has_time(answer)},
    # "this window" tasks: only Iris's context line says which window is meant; run_task puts this Notepad in front
    {"name": "front_read", "text": "Wat staat er in dit venster?", "setup": "lijstje: appels peren",
     "check": lambda answer, _pid, _new: "appels" in (answer or "").lower()},
    {"name": "front_type", "text": "Typ hier: hallo wereld", "setup": "",
     "check": lambda answer, pid, _new: "hallo wereld" in edit_value(pid)},
]


def run_task(task: dict[str, Any], journal: Path, runs: int) -> list[dict[str, Any]]:
    """Run one task `runs` times; each run gets its own Notepad, which dies through its Popen even on a raise."""
    rows: list[dict[str, Any]] = []
    for _ in range(runs):
        row: dict[str, Any] = {"task": task["name"], "seconds": None, "model_calls": None, "tool_calls": None,
                               "passed": False}
        proc = start_notepad()  # kept by object; killed below through that same handle only
        try:
            win = wait_window(proc.pid)
            if win is None:
                row["error"] = f"no window for pid {proc.pid} within the timeout"
            else:
                title = str(win.window_text())
                win.set_focus()  # the scroll task needs its Notepad in the foreground
                setup = str(task.get("setup") or "")
                if setup:
                    type_into(proc.pid, setup)
                    time.sleep(0.5)  # let the typed text settle before the request goes out
                offset = journal.stat().st_size if journal.exists() else 0
                agent = make_agent(journal, confirm_for(title))
                started = time.monotonic()
                try:
                    answer = agent.handle(str(task["text"]).format(title=title))
                except Exception as exc:  # a broken run is a failed run; the Notepad still dies below
                    row["error"] = f"{type(exc).__name__}: {exc}"
                    answer = None
                row["seconds"] = round(time.monotonic() - started, 2)
                new_lines = _new_lines(journal, offset)
                timing: dict[str, Any] = next((e for e in reversed(new_lines) if e.get("event") == "timing"), {})
                row["model_calls"] = timing.get("llm_calls")
                row["tool_calls"] = timing.get("tool_calls")
                try:
                    row["passed"] = bool(task["check"](answer, proc.pid, new_lines))
                except Exception as exc:  # a check that itself blows up (a closed window) fails the run too
                    row["error"] = f"check failed: {type(exc).__name__}: {exc}"
        finally:
            proc.kill()  # this Notepad only, by its own handle -- never by name
        rows.append(row)
    return rows


def summarize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per task in task order: median seconds, median model calls and passes out of N."""
    summary: list[dict[str, Any]] = []
    for name in dict.fromkeys(str(r["task"]) for r in rows):  # the task order, no duplicates
        group = [r for r in rows if r["task"] == name]
        seconds = [float(r["seconds"]) for r in group if isinstance(r["seconds"], (int, float))]
        calls = [int(r["model_calls"]) for r in group
                 if isinstance(r["model_calls"], (int, float))]
        summary.append({"task": name, "median_s": round(statistics.median(seconds), 2) if seconds else None,
                        "median_model_calls": statistics.median(calls) if calls else None,
                        "passed": sum(1 for r in group if r["passed"]), "runs": len(group)})
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Iris on real tasks with the real model; each task gets its own Notepad.")
    ap.add_argument("--repeat", type=int, default=3, help="runs per task (default 3)")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    names = [str(t["name"]) for t in TASKS]
    ap.add_argument("--only", action="append", choices=names, metavar="TASK",
                    help="run only this task (repeatable): " + ", ".join(names))
    args = ap.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="iris-livebench-") as tmp:
        home = Path(tmp)  # same layout as tools/bench.py: every Iris file lands under <tmp>/.iris/
        # read your real config path before the env changes below: the scratch run must still find your model server
        from iris.config import config_path  # stdlib-only module, safe to import here

        real_config = Path(config_path())
        for key, value in scratch_env(home).items():
            os.environ[key] = value
        os.environ.pop("IRIS_OVERLAY", None)
        if real_config.is_file() and str(real_config) != os.environ["IRIS_CONFIG"]:
            Path(os.environ["IRIS_CONFIG"]).parent.mkdir(parents=True, exist_ok=True)  # the scratch .iris is new
            shutil.copyfile(real_config, os.environ["IRIS_CONFIG"])  # the model your normal Iris uses still answers
        journal = home / ".iris" / "journal.jsonl"

        rows: list[dict[str, Any]] = []
        for task in TASKS:
            if args.only and task["name"] not in args.only:
                continue
            rows.extend(run_task(task, journal, args.repeat))

    summary = summarize(rows)
    if args.json:
        print(json.dumps(summary, indent=1))
    else:
        for s in summary:
            print(f"{s['task']}: median {s['median_s']} s over {s['runs']} runs, "
                  f"{s['median_model_calls']} model calls, {s['passed']}/{s['runs']} passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
