"""Live check tests -- fakes only; the real model server is never asked and nothing touches the desktop.

The script itself talks to LM Studio over HTTP; here a fake stands in that validates messages the way LM Studio
does (HTTP 400 for a tool call without a "type" or a tool result with an unknown id), so every check runs against
something as strict as the real server and the history shapes it builds are pinned. The three exit codes are tested
through run_checks: all pass, one check fails, and a server that does not answer at all.
"""

from __future__ import annotations

import urllib.error
from email.message import Message
from typing import Any

import pytest

from iris.llm import Reply, Stopped, ToolCall
from tools import livecheck


class FakeClock:
    """A clock that moves `step` seconds on every read, so a test makes time pass without waiting."""

    def __init__(self, start: float = 0.0, step: float = 0.25) -> None:
        self.value = start
        self.step = step

    def __call__(self) -> float:
        now = self.value
        self.value += self.step
        return now


def _http_400(what: str) -> urllib.error.HTTPError:
    """The refusal LM Studio sends for a message history it will not accept."""
    return urllib.error.HTTPError("http://fake/v1/chat/completions", 400, f"Bad Request: {what}", Message(), None)


class FakeLMStudio:
    """Stands in for iris.llm.LMStudio: validates like LM Studio and replays a scripted answer.

    With `calls` on (the default) a request without a tool result gets the clock call; once the history holds a
    tool result the answer is plain text (`text`). `honors_stop=False` ignores stop(), so check_stop can see what
    happens when a server never stops generating.
    """

    def __init__(self, calls: bool = True, text: str = "Het is 14:03.", honors_stop: bool = True) -> None:
        self.calls = calls
        self.text = text
        self.honors_stop = honors_stop

    def _validate(self, messages: list[dict[str, Any]]) -> None:
        """The two rules LM Studio enforces on a history; break either and it answers HTTP 400."""
        known: set[str] = set()
        for m in messages:
            if m.get("role") == "assistant":
                for tc in m.get("tool_calls") or []:
                    if "type" not in tc:
                        raise _http_400("a tool call without a type")
                    known.add(str(tc.get("id", "")))
            elif m.get("role") == "tool" and str(m.get("tool_call_id")) not in known:
                raise _http_400(f"unknown tool_call_id {m.get('tool_call_id')}")

    def _reply(self, messages: list[dict[str, Any]]) -> Reply:
        self._validate(messages)
        if any(m.get("role") == "tool" for m in messages):  # the tool result is in: answer in plain text
            return Reply(self.text, [], {"role": "assistant", "content": self.text})
        if not self.calls:
            return Reply("Het is 14:03.", [], {"role": "assistant", "content": "Het is 14:03."})
        # the same shape _message_to_reply keeps in Reply.raw for a streamed tool call
        raw = {"role": "assistant", "content": "",
               "tool_calls": [{"id": "call_1", "type": "function",
                               "function": {"name": "clock", "arguments": "{}"}}]}
        return Reply("", [ToolCall("call_1", "clock", {})], raw)

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        return self._reply(messages)

    def chat_until(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                   stop: Any) -> Reply:
        for _ in range(200):  # the streamed lines; before each one the real chat_until calls stop()
            if self.honors_stop and stop():
                raise Stopped
        return self._reply(messages)


class UnreachableLM:
    """A server that does not answer at all: every request dies on the connection."""

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        raise urllib.error.URLError("connection refused")


def test_the_fake_refuses_what_lm_studio_refuses() -> None:
    """The fake is only worth its keep if it validates like LM Studio: no type in a tool call, or a tool result
    naming an unknown id, must come back as HTTP 400 -- the histories livecheck builds pass, broken ones do not."""
    fake = FakeLMStudio()
    good: list[dict[str, Any]] = [
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "clock", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "14:03"}]
    assert fake._reply(good).text == "Het is 14:03."  # the shape livecheck sends is accepted
    no_type = [{"role": "assistant", "content": "",
                "tool_calls": [{"id": "call_1", "function": {"name": "clock", "arguments": "{}"}}]}]
    with pytest.raises(urllib.error.HTTPError) as err:
        fake._reply(no_type)
    assert err.value.code == 400
    unknown_id = [{"role": "tool", "tool_call_id": "call_9", "content": "14:03"}]
    with pytest.raises(urllib.error.HTTPError) as err2:
        fake._reply(unknown_id)
    assert err2.value.code == 400


def test_every_check_passes_against_a_validating_fake() -> None:
    """All four checks pass against the strict fake; one `ok` line per check, in order."""
    code, lines = livecheck.run_checks(FakeLMStudio(), clock=FakeClock())
    assert code == 0
    names = [line.split()[1] for line in lines]
    assert names == ["chat_calls_clock", "chat_until_calls_clock", "tool_then_text", "stop_stops"]
    assert all(line.startswith("ok   ") and line.endswith(" s") for line in lines)


def test_chat_checks_need_a_tool_call() -> None:
    """(a) and (b): a server that answers with text instead of the clock call fails both checks."""
    fake = FakeLMStudio(calls=False)
    with pytest.raises(ValueError, match="chat answered without a call to the clock tool"):
        livecheck.check_chat(fake)
    with pytest.raises(ValueError, match="chat_until answered without a call to the clock tool"):
        livecheck.check_chat_until(fake)


def test_tool_then_text_needs_a_text_answer() -> None:
    """(c): after the tool result is in the history, an empty answer fails the check."""
    with pytest.raises(ValueError, match="the model gave no text answer after the tool result"):
        livecheck.check_tool_then_text(FakeLMStudio(text=""))


def test_stop_check_fails_when_the_model_keeps_generating() -> None:
    """(d): a server that ignores stop() never raises Stopped and fails the check."""
    with pytest.raises(ValueError, match="the model kept generating although stop turned True"):
        livecheck.check_stop(FakeLMStudio(honors_stop=False), clock=FakeClock())


def test_stop_check_fails_when_stopped_arrives_too_late() -> None:
    """(d): Stopped within 2 s more of the stop turning True; a server that takes longer fails with its seconds."""
    fake = FakeLMStudio(honors_stop=True)
    clock = FakeClock(step=2.0)  # every read is 2 s later, so the measured wait comes out at 4.0 s
    with pytest.raises(ValueError, match=r"Stopped came 4\.0 s into the stream, beyond the 3 s budget"):
        livecheck.check_stop(fake, clock=clock)


def test_stop_check_asks_for_a_long_answer_and_ignores_a_slow_start() -> None:
    """(d): a tool call ends before the stop comes, so it must not be asked for; the first token may take long."""
    clock = FakeClock()

    class SlowStart(FakeLMStudio):
        def chat_until(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], stop: Any) -> Reply:
            assert tools == [] and "1500 words" in messages[0]["content"]
            clock.value += 30.0  # the model loads or reads the prompt; no line has come yet
            return super().chat_until(messages, tools, stop)

    livecheck.check_stop(SlowStart(), clock=clock)


def test_exit_code_1_when_a_check_fails() -> None:
    """One failing check gives exit code 1; the other checks still run and their lines are printed too."""
    code, lines = livecheck.run_checks(FakeLMStudio(calls=False), clock=FakeClock())
    assert code == 1
    assert lines[0].startswith("FAIL chat_calls_clock: ValueError: chat answered without a call to the clock tool")
    assert lines[1].startswith("FAIL chat_until_calls_clock:")
    assert lines[2] == "FAIL tool_then_text: ValueError: the first chat_until gave no call to the clock tool"
    assert lines[3].startswith("ok   stop_stops")  # the checks that can pass still run and pass


def test_exit_code_0_and_2() -> None:
    """Exit code 0 when every check passes; 2 with a single FAIL line when the server does not answer at all."""
    code, _lines = livecheck.run_checks(FakeLMStudio(), clock=FakeClock())
    assert code == 0
    code, lines = livecheck.run_checks(UnreachableLM())
    assert code == 2
    assert lines == ["FAIL chat_calls_clock: URLError: <urlopen error connection refused>"]  # run ends at first refusal


def test_main_prints_one_line_per_check_and_returns_the_code(monkeypatch: pytest.MonkeyPatch,
                                                             capsys: pytest.CaptureFixture[str]) -> None:
    """main() wires make_llm to run_checks: one line per check on stdout and the code as the exit code."""
    real_run = livecheck.run_checks  # main uses a real clock; hand it the fake so nothing waits on time
    monkeypatch.setattr(livecheck, "run_checks", lambda llm: real_run(llm, clock=FakeClock()))
    monkeypatch.setattr(livecheck, "make_llm", lambda: FakeLMStudio())
    assert livecheck.main() == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 4 and all(line.startswith("ok   ") for line in out)
    monkeypatch.setattr(livecheck, "make_llm", lambda: UnreachableLM())
    assert livecheck.main() == 2
    assert capsys.readouterr().out.strip() == "FAIL chat_calls_clock: URLError: <urlopen error connection refused>"
