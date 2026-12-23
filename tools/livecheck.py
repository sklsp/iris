"""Live check: the four things the model server must do for Iris, against the real server -- for the operator only.

    python tools/livecheck.py     # one line per check: ok <name> <seconds> s or FAIL <name>: <reason>

Where tools/livebench.py measures how fast Iris works on real tasks, this script asks the configured server
(iris.llm.LMStudio, whatever model IRIS_LLM_URL, settings.json or config.toml names) a few dry things and checks
what Iris leans on: that chat and chat_until each give a tool call for one harmless dry `clock` tool, that a second
chat_until accepts the first reply's raw assistant message plus its tool result and answers in plain text (this is
where LM Studio validates our history shape), and that a cancel really stops generation (chat_until raising Stopped).
No desktop, no real tool runs and no file is written; like tools/livebench.py this never runs in tests or CI:
tests/test_livecheck.py works with fakes only. Exit code 0 when every check passes, 1 when one fails, 2 when the
server does not answer at all, so it works as a health gate before a longer live run.
"""

from __future__ import annotations

import time
import urllib.error
from collections.abc import Callable
from typing import Any

# One harmless dry tool: the server sees it in `tools` and may call it, but nothing runs anywhere.
CLOCK_TOOL = {"type": "function",
              "function": {"name": "clock", "description": "Says the current time. A dry tool for this check.",
                           "parameters": {"type": "object", "properties": {}}}}

QUESTION = "Please call the clock tool now."
# A tool call is done in a second, before a stop could end it; this answer takes far longer.
LONG_QUESTION = "Write a story of at least 1500 words about a lighthouse keeper."


def check_chat(llm: Any) -> None:
    """(a) chat gives a tool call for the dry clock tool; raises ValueError when it answers with text instead."""
    reply = llm.chat([{"role": "user", "content": QUESTION}], [CLOCK_TOOL])
    if not reply.calls or reply.calls[0].name != "clock":
        raise ValueError("chat answered without a call to the clock tool")


def check_chat_until(llm: Any) -> None:
    """(b) chat_until gives the same tool call through the streamed path; nothing stops it here."""
    reply = llm.chat_until([{"role": "user", "content": QUESTION}], [CLOCK_TOOL], lambda: False)
    if not reply.calls or reply.calls[0].name != "clock":
        raise ValueError("chat_until answered without a call to the clock tool")


def check_tool_then_text(llm: Any) -> None:
    """(c) after one round trip gave its clock call, a second chat_until with that raw assistant message and a
    tool result gives a plain text answer; LM Studio validates our history shape on this very request."""
    first = llm.chat_until([{"role": "user", "content": QUESTION}], [CLOCK_TOOL], lambda: False)
    if not first.calls or first.calls[0].name != "clock":
        raise ValueError("the first chat_until gave no call to the clock tool")
    call = first.calls[0]
    history = [{"role": "user", "content": QUESTION}, first.raw,
               {"role": "tool", "tool_call_id": call.id, "content": "14:03"}]
    second = llm.chat_until(history, [CLOCK_TOOL], lambda: False)
    if not second.text.strip():
        raise ValueError("the model gave no text answer after the tool result")


def check_stop(llm: Any, clock: Callable[[], float] = time.monotonic) -> None:
    """(d) a stop that turns True 1 s into the stream makes chat_until raise Stopped within 2 s more.

    The time starts at the first streamed line, so a model that is slow to begin does not fail this."""
    from iris.llm import Stopped

    seen: list[float] = []

    def stop() -> bool:
        now = clock()
        if not seen:
            seen.append(now)
            return False
        return now - seen[0] >= 1.0

    try:
        llm.chat_until([{"role": "user", "content": LONG_QUESTION}], [], stop)
    except Stopped:
        waited = clock() - seen[0]
        if waited > 3.0:  # 1 s until the stop turns True plus the 2 s it may still take
            raise ValueError(f"Stopped came {waited:.1f} s into the stream, beyond the 3 s budget") from None
        return
    raise ValueError("the model kept generating although stop turned True")


def make_llm() -> Any:
    """The configured server itself: whatever IRIS_LLM_URL, settings.json or config.toml names."""
    from iris.llm import LMStudio

    return LMStudio()


def run_checks(llm: Any, clock: Callable[[], float] = time.monotonic) -> tuple[int, list[str]]:
    """Every check against `llm`, one line each; returns the exit code (0 all pass, 1 a check fails, 2 the server
    does not answer at all) and those lines. A connection-level error ends the run: the remaining checks would meet
    the same wall. An HTTPError means the server did answer, with a refusal, so it is a failed check."""
    lines: list[str] = []
    code = 0
    checks: list[tuple[str, Callable[[Any], None]]] = [
        ("chat_calls_clock", check_chat),
        ("chat_until_calls_clock", check_chat_until),
        ("tool_then_text", check_tool_then_text),
        ("stop_stops", lambda llm: check_stop(llm, clock)),  # the only check that needs a clock of its own
    ]
    for name, fn in checks:
        started = time.monotonic()
        try:
            fn(llm)
        except urllib.error.HTTPError as exc:  # answered with a refusal: this check failed, the next one may pass
            lines.append(f"FAIL {name}: HTTP {exc.code} {exc.reason}")
            code = 1
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            lines.append(f"FAIL {name}: {type(exc).__name__}: {exc}")
            return 2, lines
        except Exception as exc:  # a check that blows up is a failed check; the next one still runs
            lines.append(f"FAIL {name}: {type(exc).__name__}: {exc}")
            code = 1
        else:
            lines.append(f"ok   {name}  {time.monotonic() - started:.1f} s")
    return code, lines


def main() -> int:
    """Runs every check against the configured server and prints one line per check."""
    code, lines = run_checks(make_llm())
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
