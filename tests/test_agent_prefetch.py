"""Tests for Agent.prefetch: the first model step that starts before a request is final, and its reuse in _handle."""

import json
import threading
import time
from typing import Any

from iris.agent import Agent, Journal
from iris.llm import Reply, ToolCall
from iris.tools import CONFIRM, SAFE, Tool


class GatedLLM:
    """A chat that blocks on one gate per call, like a slow model server; each answer names the text asked about.

    With free=True later calls answer at once, so a request run inline by the test never deadlocks it."""

    def __init__(self):
        self.calls: list[list[dict[str, Any]]] = []  # every messages list, in the order calls started
        self.gates: list[threading.Event] = []       # one per call; release_all lets them finish
        self.free = False
        self._lock = threading.Lock()

    def chat(self, messages, tools):
        with self._lock:
            self.calls.append(messages)
            gate = threading.Event()
            self.gates.append(gate)
        if not self.free:
            assert gate.wait(5), "the test never released this call"
        text = str(messages[-1]["content"])
        return Reply("answer for " + text, [], {"role": "assistant", "content": "answer for " + text})

    def await_call(self, count):
        """Wait until at least `count` calls have started; fails loudly after five seconds."""
        deadline = time.monotonic() + 5
        while len(self.calls) < count:
            if time.monotonic() > deadline:
                raise AssertionError(f"only {len(self.calls)} chat calls started")
            time.sleep(0.01)

    def release_all(self):
        for gate in self.gates:
            gate.set()


def tool(tier, fn):
    return Tool("status", "", {}, [], tier, fn)


class ScriptedLLM:
    """Plays back replies in order; an exception entry is raised instead of returned. Agent calls llm.chat."""

    def __init__(self, *replies):
        self.replies = list(replies)

    def chat(self, messages, tools):
        r = self.replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r


def answer(text):
    return Reply(text, [], {"role": "assistant", "content": text})


def agent(tmp_path, llm, confirm=lambda q: True, tools=None, name="j"):
    if tools is None:
        tools = {"status": tool(SAFE, lambda **kw: "ok")}
    # a fixed window title instead of the real foreground: no test may depend on what window happens to be open
    return Agent(llm, confirm, Journal(tmp_path / f"{name}.jsonl"), tools, foreground=lambda: "")


def journal_events(tmp_path):
    """Every line of the journal, in order, without its timestamp."""
    return [{k: v for k, v in json.loads(line).items() if k != "t"}
            for line in (tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()]


def timing_entry(tmp_path):
    entries = [e for e in journal_events(tmp_path) if e["event"] == "timing"]
    assert len(entries) == 1, f"expected exactly one timing entry, got {len(entries)}"
    return entries[0]


def test_hit_uses_the_prefetch_and_makes_one_call_total(tmp_path):
    llm = GatedLLM()
    a = agent(tmp_path, llm)
    a.prefetch("open notepad")
    llm.await_call(1)      # the prefetch thread is inside chat now, blocking like a slow server
    llm.release_all()
    answer = a.handle("Open Notepad.")  # case, spacing and the trailing dot differ; the key still matches

    assert answer == "answer for open notepad"
    assert len(llm.calls) == 1  # ONE chat call in total: the request reused the prefetched step
    sent = llm.calls[0]
    assert [m["role"] for m in sent] == ["system", "user"]
    assert sent[-1]["content"] == "open notepad"              # the text as it was spoken, before it became final
    assert sent[0]["content"] == a.messages[0]["content"]     # a fresh system prompt, like the history's

    events = journal_events(tmp_path)
    assert {"event": "prefetch", "hit": True} in events
    assert timing_entry(tmp_path)["prefetched"] is True       # the hit says so; a miss carries no such key at all


def test_different_words_miss_and_pay_for_a_full_model_call(tmp_path):
    llm = GatedLLM()
    a = agent(tmp_path, llm)
    a.prefetch("open notepad")
    llm.await_call(1)      # the guess is inside chat now
    llm.free = True        # later calls answer at once: this request runs inline and must never block on a gate
    llm.release_all()      # let the guess finish; it is about a different text than this one

    assert a.handle("turn off the lights").startswith("answer for turn off")  # the model answered THIS request
    assert len(llm.calls) == 2  # the guess was dropped and the request paid for its own call

    events = journal_events(tmp_path)
    assert {"event": "prefetch", "hit": False} in events      # a miss is logged too, so hits stay measurable
    assert "prefetched" not in timing_entry(tmp_path)


def test_prefetch_error_is_answered_exactly_like_a_chat_error(tmp_path):
    down = OSError("Connection refused")  # LM Studio not running: chat raises this, and the prefetch must meet it too

    a = agent(tmp_path, ScriptedLLM(down))  # its chat fails in the thread; handle meets that failure like chat would
    a.prefetch("open notepad")
    assert a.handle("Open Notepad.") == "I can't reach the model in LM Studio right now. Try again in a moment."

    events = journal_events(tmp_path)
    assert {"event": "llm_error", "error": "OSError('Connection refused')"} in events  # journaled like any chat error

    control = agent(tmp_path, ScriptedLLM(down), name="control")  # the same request with no prefetch at all
    assert control.handle("Open Notepad.") == "I can't reach the model in LM Studio right now. Try again in a moment."


def test_second_prefetch_replaces_the_first(tmp_path):
    llm = GatedLLM()
    a = agent(tmp_path, llm)
    a.prefetch("open notepad")            # the first guess starts its call...
    llm.await_call(1)
    a.prefetch("turn on the lights")      # ...and is replaced before this request arrives
    llm.await_call(2)                     # the second prefetch made its own call; the first's answer will never be used
    llm.release_all()

    assert a.handle("Turn on the Lights!").startswith("answer for turn on the lights")  # the SECOND reply was used
    assert len(llm.calls) == 2            # no third call: even the hit replaced one
    events = journal_events(tmp_path)
    assert {"event": "prefetch", "hit": True} in events


def test_reflex_phrase_never_starts_a_thread(tmp_path):
    def chat(messages, tools):
        raise AssertionError("a fixed phrase must never reach the model")

    a = agent(tmp_path, chat, tools={"clock": tool(SAFE, lambda **kw: "12:00")})
    a.prefetch("what time is it")  # an exact reflex phrase: match() maps it to ("clock", {}) without the model
    assert a._prefetch is None     # no thread was started; there is nothing to ask the model about a fixed phrase


def test_prefetch_never_changes_the_history(tmp_path):
    llm = GatedLLM()
    a = agent(tmp_path, llm)
    before = json.loads(json.dumps(a.messages))  # a deep copy of the fresh history: just its system prompt

    a.prefetch("open notepad")
    assert a.messages == before                  # starting a prefetch changed nothing, synchronously
    llm.await_call(1)                            # its thread ran chat with its own copy of the history...
    assert a.messages == before                  # ...and still nothing in the agent's history moved


def test_prefetched_tool_call_still_goes_through_confirm(tmp_path):
    ran: list[tuple[str, dict[str, Any]]] = []

    def click(**kw):
        ran.append(("click", kw))
        return "clicked"

    call_reply = Reply("", [ToolCall("id-1", "click", {"target": "OK"})],
                       {"role": "assistant", "content": "", "tool_calls": [
                           {"id": "id-1", "type": "function", "function": {"name": "click", "arguments": "{}"}}]})

    # the user says no to every question; the prefetched reply already asks for click, so handle joins and reuses it
    a = agent(tmp_path, ScriptedLLM(call_reply, answer("Done.")), confirm=lambda question: False,
              tools={"click": Tool("click", "", {}, [], CONFIRM, click)})
    a.prefetch("press ok")   # its reply already asks for click; handle joins the thread and reuses that call

    assert ran == []         # before anything: nothing has run yet
    assert a.handle("Press OK") == "Done."  # the hit's call went through confirm, was declined, then the model answered
    assert ran == []         # a declined call never runs, prefetched or not
    events = journal_events(tmp_path)
    click_entry = next(e for e in events if e["event"] == "tool" and e["tool"] == "click")
    assert click_entry["tier"] == "confirm" and click_entry["outcome"] == "declined"


def _wait_prefetch(a):
    """The prefetch thread really runs; join it so the reply is in place before handle reads it."""
    a._prefetch[2].thread.join(5)


def test_a_prefetched_tool_call_runs_once_and_the_next_step_asks_the_model(tmp_path):
    # the prefetched first step calls a tool; the step after it must be a real model call, never the same reply again
    ran: list[int] = []
    first = Reply("", [ToolCall("c1", "status", {})],
                  {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                                       "function": {"name": "status",
                                                                                    "arguments": "{}"}}]})
    llm = ScriptedLLM(first, answer("done"))
    def status(**kw: Any) -> str:
        ran.append(1)
        return "ok"

    a = agent(tmp_path, llm, tools={"status": tool(SAFE, status)})
    a.prefetch("check the status")
    _wait_prefetch(a)
    assert a.handle("Check the status.") == "done"
    assert ran == [1] and llm.replies == []  # one tool run, then the scripted answer came from a real call


def test_a_prefetch_made_before_the_history_changed_is_not_used(tmp_path):
    llm = ScriptedLLM(answer("from the prefetch"), answer("fresh"))
    a = agent(tmp_path, llm)
    a.prefetch("open notepad")
    _wait_prefetch(a)
    a.messages.append({"role": "user", "content": "something said in between"})  # the history moved on
    a.messages.append({"role": "assistant", "content": "ok"})
    assert a.handle("open notepad") == "fresh"
    assert {"event": "prefetch", "hit": False} in journal_events(tmp_path)


def test_no_prefetch_starts_while_a_request_is_being_handled(tmp_path):
    started: list[str] = []

    class LLM:
        def __init__(self):
            self.replies = [Reply("", [ToolCall("c1", "status", {})],
                                  {"role": "assistant", "content": "", "tool_calls": [
                                      {"id": "c1", "type": "function",
                                       "function": {"name": "status", "arguments": "{}"}}]}), answer("done")]

        def chat(self, messages, tools):
            started.append(str(messages[-1].get("content")))
            return self.replies.pop(0)

    holder: dict[str, Any] = {}

    def status(**kw):
        holder["agent"].prefetch("open notepad")  # mid-request, as a pause in the next utterance could be
        return "ok"

    a = agent(tmp_path, LLM(), tools={"status": tool(SAFE, status)})
    holder["agent"] = a
    assert a.handle("check the status") == "done"
    assert a._prefetch is None and "open notepad" not in started  # nothing was started or kept
