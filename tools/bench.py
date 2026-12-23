"""Measure Iris without a model: how fast it starts, what one agent turn costs besides the model, how fast the
dashboard answers, how long a screenshot takes, how big the prompt is, how fast a reflex answers, what a prefetched
request saves and how fast a cancel lands. Every run uses a scratch ~/.iris, so it never touches yours.

    python tools/bench.py            the eight measurements, as text
    python tools/bench.py --json     the same as JSON, to compare two runs

1. cold start of `python -m iris --help` and `python -m iris doctor` (median of 5 runs) and the 15 slowest imports
   of each (`-X importtime`, cumulative);
2. the overhead of one agent turn without the model: a fake model asks for one dry tool and then answers, so a turn
   is two model calls, building the prompt and the tool list, parsing the call, running the tool and two journal
   writes (median of 200 turns, after 20 to warm up);
3. the dashboard: from starting `python -m iris dashboard` to its first answer, and one GET / once it runs;
4. a screenshot: the whole screen captured in process through GDI and encoded as a PNG, median of 5;
5. the prompt: the system prompt plus the JSON tool schemas the model gets on every call, in characters and in
   tokens, estimated as characters / 4 (a proxy: the real tokenizer is the model's own);
6. a reflex: "pauze" answered by a dry media_key with no model call at all -- the median of 200 calls after
   20 warm-up ones;
7. a prefetched request: handle() called HEAD_START_S into the fake model's THINK_S-second thought about the same
   text, what Agent.prefetch buys, versus none -- the median of 10 runs each;
8. a cancel: from setting agent.cancel, CANCEL_AT_S into the fake model's THINK_S-second call via a
   threading.Timer, to handle() returning -- how fast Cancel actually stops Iris; the median of 10 runs.

The numbers depend on the machine; compare runs made on the same one.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parent.parent
TODAY = "Sunday 01 November 2026"  # the eval's fixed date, so the prompt is the same on every run
THINK_S = 0.40        # seconds the bench's fake model spends thinking over one call in prefetch_saving
HEAD_START_S = 0.25   # how much of that thought has passed before handle() takes it over, in seconds
CANCEL_AT_S = 0.05    # how far into the call cancel_speed sets agent.cancel, so a run never waits out the sleep


def scratch_env(home: Path) -> dict[str, str]:
    """An environment that points every Iris file into `home` and the model server at a closed port."""
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONUTF8": "1",
           "IRIS_LLM_URL": "http://127.0.0.1:9/v1", "IRIS_BROWSER_PROFILE": str(home / "no-browser"),
           "IRIS_START_MENU": str(home / "start-menu"), "IRIS_CHIME": "0"}
    for var, name in (("IRIS_CONFIG", "config.toml"), ("IRIS_JOURNAL", "journal.jsonl"), ("IRIS_SKILLS", "skills"),
                      ("IRIS_SETTINGS", "settings.json"), ("IRIS_NOTES", "notes.md"),
                      ("IRIS_REMINDERS", "reminders.json"), ("IRIS_QUEUE", "queue.json"),
                      ("IRIS_TRASH_DIR", "trash")):
        env[var] = str(home / ".iris" / name)
    env.pop("IRIS_OVERLAY", None)
    return env


def cold(args: list[str], env: dict[str, str], runs: int = 5) -> dict[str, float]:
    """Median and best wall time of `python -m iris <args>`, in seconds."""
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        subprocess.run([sys.executable, "-m", "iris", *args], env=env, cwd=ROOT, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        times.append(time.perf_counter() - t0)
    return {"median_s": round(statistics.median(times), 3), "best_s": round(min(times), 3)}


def slowest_imports(args: list[str], env: dict[str, str], top: int = 15) -> list[tuple[str, float]]:
    """The `top` imports with the largest cumulative time (ms) under -X importtime."""
    r = subprocess.run([sys.executable, "-X", "importtime", "-m", "iris", *args], env=env, cwd=ROOT,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                       timeout=120)
    rows = []
    for line in r.stderr.splitlines():
        if not line.startswith("import time:") or "imported package" in line:
            continue
        _self, cumulative, name = line.split(":", 1)[1].split("|")
        rows.append((name.strip(), int(cumulative) / 1000))
    return sorted(rows, key=lambda row: row[1], reverse=True)[:top]


def per_turn(home: Path, turns: int = 200, warm: int = 20) -> dict[str, float | int]:
    """Milliseconds Iris itself spends on one request whose model is instant (see the module docstring)."""
    for key, value in scratch_env(home).items():
        os.environ[key] = value
    from iris.agent import Agent, Journal
    from iris.llm import LMStudio, Reply, ToolCall

    class FakeModel:
        """Asks for the clock (a dry, safe tool), then answers; costs nothing."""

        def __init__(self) -> None:
            self.n = 0

        def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
            self.n += 1
            if self.n % 2:
                call = ToolCall(f"c{self.n}", "clock", {})
                return Reply("", [call], {"role": "assistant", "content": "", "tool_calls": [
                    {"id": call.id, "type": "function", "function": {"name": "clock", "arguments": "{}"}}]})
            return Reply("It is nine.", [], {"role": "assistant", "content": "It is nine."})

    agent = Agent(cast(LMStudio, FakeModel()), lambda q: True, Journal(home / ".iris" / "journal.jsonl"), today=TODAY)
    times = []
    for i in range(warm + turns):
        t0 = time.perf_counter()
        agent.handle(f"what time is it, request {i}")
        if i >= warm:
            times.append((time.perf_counter() - t0) * 1000)
    return {"median_ms": round(statistics.median(times), 2), "p90_ms": round(sorted(times)[int(len(times) * 0.9)], 2),
            "turns": turns, "history_messages": len(agent.messages)}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def dashboard(env: dict[str, str]) -> dict[str, float | int | None]:
    """Seconds from starting the dashboard to its first answer, and one GET / once it runs."""
    port = _free_port()
    t0 = time.perf_counter()
    proc = subprocess.Popen([sys.executable, "-m", "iris", "dashboard", "--port", str(port)], env=env, cwd=ROOT,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    first = None
    try:
        while time.perf_counter() - t0 < 60:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
                    r.read()
                first = time.perf_counter() - t0
                break
            except OSError:
                time.sleep(0.02)
        warm = []
        for _ in range(20):
            t1 = time.perf_counter()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
                size = len(r.read())
            warm.append((time.perf_counter() - t1) * 1000)
    finally:
        proc.terminate()
        proc.wait(10)
    return {"start_to_first_answer_s": round(first, 3) if first else None,
            "get_page_median_ms": round(statistics.median(warm), 2), "page_bytes": size}


def prompt_size(home: Path) -> dict[str, int]:
    """What the model gets on every call before the conversation: the system prompt and the tool schemas."""
    for key, value in scratch_env(home).items():
        os.environ[key] = value
    from iris.agent import system_prompt
    from iris.registry import active_tools

    tools = active_tools()
    prompt = system_prompt(name="Jay", today=TODAY)
    schemas = json.dumps([t.schema() for t in tools.values()], ensure_ascii=False)
    chars = len(prompt) + len(schemas)
    return {"tools": len(tools), "system_chars": len(prompt), "schema_chars": len(schemas), "chars": chars,
            "tokens_estimate": chars // 4}


def screen_capture(home: Path) -> dict[str, float | int | None]:
    """Median milliseconds of five desktop._capture calls over the whole virtual screen, plus the PNG's size."""
    from iris.desktop import _area, _capture

    times = []
    for _ in range(5):
        t0 = time.perf_counter()
        png = _capture(_area(""))
        if not png:
            return {"median_ms": None}
        times.append((time.perf_counter() - t0) * 1000)
    return {"median_ms": round(statistics.median(times), 2), "png_bytes": len(png)}


def reflex(home: Path, calls: int = 200, warm: int = 20) -> dict[str, float | int]:
    """Milliseconds of one "pauze" answered by a dry media_key with no model call at all (see the module docstring)."""
    for key, value in scratch_env(home).items():
        os.environ[key] = value
    def dry_media_key(key: str) -> str:
        """Stands in for the real tool so this run never presses a key; only the reflex path is measured."""
        return "dry"

    class FakeModel:
        """A reflex never asks the model; if one ever does, this raises and the run fails loudly."""

        def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> None:
            raise AssertionError("the model was called for a reflex")

    from iris.agent import Agent, Journal
    from iris.llm import LMStudio
    from iris.tools import SAFE, Tool

    agent = Agent(cast(LMStudio, FakeModel()), lambda q: True, Journal(home / ".iris" / "journal.jsonl"), today=TODAY,
                  tools={"media_key": Tool("media_key", "", {}, [], SAFE, dry_media_key)})
    times = []
    for i in range(warm + calls):
        t0 = time.perf_counter()
        agent.handle("pauze")
        elapsed = (time.perf_counter() - t0) * 1000  # taken every round, so a fake clock stays in step during warm-up
        if i >= warm:
            times.append(elapsed)
    return {"median_ms": round(statistics.median(times), 2), "calls": calls}


def prefetch_saving(home: Path, runs: int = 10) -> dict[str, float]:
    """Milliseconds handle() takes when Agent.prefetch started HEAD_START_S s before it, versus none at all.

    The fake model thinks THINK_S s over one call -- a sleep in this file only, never in tests. A run whose request
    is finalised while that thought still goes waits out only what is left of it; without prefetch handle pays
    the whole thing."""
    for key, value in scratch_env(home).items():
        os.environ[key] = value

    from iris.agent import Agent, Journal
    from iris.llm import LMStudio, Reply

    class FakeModel:
        """Answers every request with one call and no tool steps, THINK_S s after being asked."""

        def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
            time.sleep(THINK_S)  # through bench.time, so a test that fakes the clock makes this instant too
            return Reply("Sure.", [], {"role": "assistant", "content": "Sure."})

    agent = Agent(cast(LMStudio, FakeModel()), lambda q: True, Journal(home / ".iris" / "journal.jsonl"), today=TODAY)
    hit_times, direct_times = [], []
    for i in range(runs):
        text = f"tell me something new, request {i}"  # no reflex answers these; checked with iris.reflex.match
        agent.prefetch(text)
        time.sleep(HEAD_START_S)  # the request takes shape while the fake model is still thinking about it
        t0 = time.perf_counter()
        agent.handle(text)
        hit_times.append((time.perf_counter() - t0) * 1000)
    for i in range(runs):
        text = f"tell me something new, request {i}"  # the same requests; only this time nothing was prefetched
        t0 = time.perf_counter()
        agent.handle(text)
        direct_times.append((time.perf_counter() - t0) * 1000)
    return {"prefetched_median_ms": round(statistics.median(hit_times), 2),
            "direct_median_ms": round(statistics.median(direct_times), 2)}


def cancel_speed(home: Path, runs: int = 10) -> dict[str, float]:
    """Milliseconds from setting agent.cancel to handle() returning "", median over `runs` runs.

    The fake model thinks THINK_S s per call; a threading.Timer sets the cancel CANCEL_AT_S into that thought and
    notes the moment on this file's clock, so what is measured is how fast Agent ends a request whose model call was
    already running -- the number behind Iris's Cancel button feeling instant."""
    for key, value in scratch_env(home).items():
        os.environ[key] = value

    from iris.agent import Agent, Journal
    from iris.llm import LMStudio, Reply

    marks: list[float] = []  # when each cancel was set, read on this file's clock from the Timer's own thread
    returns: list[float] = []  # when handle() returned for that run

    class FakeModel:
        """One call per request that thinks THINK_S s and gets cancelled CANCEL_AT_S into that thought."""

        def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
            timer = threading.Timer(CANCEL_AT_S, cancel_now)  # fires on its own thread, like the overlay's Cancel
            timer.start()
            try:
                time.sleep(THINK_S)  # through bench.time, so a test that fakes the clock makes this instant too
            finally:
                timer.cancel()  # never leave one armed past its thought
            return Reply("Sure.", [], {"role": "assistant", "content": "Sure."})

    def cancel_now() -> None:  # runs on the Timer's thread: note when, then set -- in that order, so t0 is not late
        marks.append(time.perf_counter())
        agent.cancel.set()

    agent = Agent(cast(LMStudio, FakeModel()), lambda q: True, Journal(home / ".iris" / "journal.jsonl"), today=TODAY)
    for i in range(runs):
        text = f"tell me something new, request {i}"  # no reflex answers these; checked with iris.reflex.match
        agent.handle(text)
        returns.append(time.perf_counter())
    gaps_ms = [(b - a) * 1000 for a, b in zip(marks, returns, strict=True)]  # one per run: cancel set to return
    return {"cancel_to_return_median_ms": round(statistics.median(gaps_ms), 2)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true", help="print the numbers as JSON")
    ap.add_argument("--runs", type=int, default=5, help="cold starts per command (default 5)")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="iris-bench-") as tmp:
        home = Path(tmp)
        env = scratch_env(home)
        result: dict[str, Any] = {
            "python": sys.version.split()[0], "platform": sys.platform,
            "help": {**cold(["--help"], env, a.runs), "slowest_imports_ms": slowest_imports(["--help"], env)},
            "doctor": {**cold(["doctor"], env, a.runs), "slowest_imports_ms": slowest_imports(["doctor"], env)},
            "turn": per_turn(home),
            "dashboard": dashboard(env),
            "capture": screen_capture(home),
            "prompt": prompt_size(home),
            "reflex": reflex(home),
            "prefetch": prefetch_saving(home),
            "cancel": cancel_speed(home),
        }
    if a.json:
        print(json.dumps(result, indent=1))
        return 0
    print(f"Python {result['python']} on {result['platform']}")
    for name in ("help", "doctor"):
        r = result[name]
        command = "--help" if name == "help" else name
        print(f"\npython -m iris {command}: median {r['median_s']} s, best {r['best_s']} s")
        for module, ms in r["slowest_imports_ms"]:
            print(f"  {ms:8.1f} ms  {module}")
    t, d, p = result["turn"], result["dashboard"], result["prompt"]
    print(f"\nOne agent turn without the model: median {t['median_ms']} ms, p90 {t['p90_ms']} ms "
          f"({t['turns']} turns; two model calls, one dry tool, two journal lines each)")
    print(f"Dashboard: first answer {d['start_to_first_answer_s']} s after start; GET / {d['get_page_median_ms']} ms "
          f"({d['page_bytes']} bytes)")
    shot = result["capture"]
    text = ("failed" if shot["median_ms"] is None
            else f"median {shot['median_ms']} ms, {shot['png_bytes']} bytes")
    print(f"\nScreenshot of the whole screen, captured in process: {text}")
    print(f"Prompt: {p['tools']} tools; system prompt {p['system_chars']} + schemas {p['schema_chars']} = "
          f"{p['chars']} characters, about {p['tokens_estimate']} tokens (characters / 4)")
    rf = result["reflex"]
    print(f"\nReflex without the model: median {rf['median_ms']} ms for 'pauze' ({rf['calls']} calls after warm-up; "
          "a dry media_key answers, the model is never called)")
    pf = result["prefetch"]
    print(f"\nPrefetched request with a fake model that thinks {THINK_S:g} s: median {pf['direct_median_ms']} ms "
          f"without prefetch, {pf['prefetched_median_ms']} ms when handle() runs {HEAD_START_S:g} s into the thought")
    cv = result["cancel"]
    print(f"\nCancel with a fake model that thinks {THINK_S:g} s: median {cv['cancel_to_return_median_ms']} ms from "
          f"setting agent.cancel, {CANCEL_AT_S:g} s into the call, to handle() returning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
