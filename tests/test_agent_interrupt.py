"""Interrupting a model call must end it at once, not after the server is done generating.

LMStudio.chat_until checks stop() between streamed lines and raises Stopped when told -- that is what closes its
connection instead of leaving generation running on the server. These tests cover every path that cancels or drops
a request: cancel during a model call, a reflex answer arriving after a prefetch, a window switch turning a
prefetch into a miss, a second prefetch replacing the first, and fakes without chat_until still working."""

import json
import threading
import time
from typing import Any

from iris.agent import Agent, Call, Journal
from iris.llm import Reply, Stopped, ToolCall
from iris.tools import SAFE, Tool


class StreamLLM:
    """A chat_until that streams like LM Studio's: between lines it checks stop() and raises Stopped when told to.

    A call blocks until stopped or `release` is set -- nothing returns on its own, so a test that gets an answer
    back proves the interrupt path ended the wait rather than the model finishing."""

    def __init__(self) -> None:
        self.started = threading.Event()   # at least one streamed call has begun
        self.closed = threading.Event()    # a call saw stop() and raised Stopped -- where the connection closes
        self.release = threading.Event()   # lets calls finish normally instead of being stopped

    def chat_until(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], stopped) -> Reply:
        self.started.set()
        while not self.release.is_set():
            if stopped():
                self.closed.set()  # this is where the real connection would close
                raise Stopped("cancelled")
            time.sleep(0.01)
        return Reply("released", [], {"role": "assistant", "content": "released"})


class ToolThenBlockLLM:
    """A chat_until that answers its first call with a tool call and blocks on every later one until stopped.

    It lets a test cancel while the follow-up model call streams, after the tool already ran."""

    def __init__(self) -> None:
        self.calls = 0
        self.second_started = threading.Event()  # the follow-up call has begun: the tool result is in the history
        self.closed = threading.Event()          # a later call saw stop() and raised Stopped
        self.release = threading.Event()         # lets blocked calls finish normally instead of being stopped

    def chat_until(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], stopped) -> Reply:
        self.calls += 1
        if self.calls == 1:
            raw = {"role": "assistant", "content": "", "tool_calls": [
                {"id": "id-clock", "type": "function", "function": {"name": "clock", "arguments": "{}"}}]}
            return Reply("", [ToolCall("id-clock", "clock", {})], raw)
        self.second_started.set()
        while not self.release.is_set():
            if stopped():
                self.closed.set()  # this is where the real connection would close
                raise Stopped("cancelled")
            time.sleep(0.01)
        return Reply("released", [], {"role": "assistant", "content": "released"})


class BrokenLLM:
    """A chat_until that raises like LM Studio does when it is down; the agent must answer as if chat had raised."""

    def chat_until(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], stopped) -> Reply:
        raise OSError("server down")


class BrokenChatLLM:
    """The same failure from plain chat(): what every fake did before the model call moved into a thread."""

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        raise OSError("server down")


class InstantLLM:
    """A chat_until that answers at once and keeps every messages list it was sent, like a model server would."""

    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []
        self.first = threading.Event()  # the first streamed call has run, so tests can wait for the prefetch

    def chat_until(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], stopped) -> Reply:
        self.calls.append([dict(m) for m in messages])
        self.first.set()
        return Reply("Ok.", [], {"role": "assistant", "content": "Ok."})


class ChatOnlyLLM:
    """Most existing fakes only have chat(); the agent must still work through plain chat."""

    def __init__(self) -> None:
        self.calls = 0

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        self.calls += 1
        return Reply("Ok.", [], {"role": "assistant", "content": "Ok."})


def make(tmp_path, llm, tools=None, front=lambda: ""):
    # context on so _front() returns the title it is given; off by default it would always be ""
    return Agent(llm, lambda q: True, Journal(tmp_path / "j.jsonl"),
                 tools if tools is not None else {}, foreground=front, context=True)


def journal(tmp_path):
    return [json.loads(line) for line in (tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()]


def test_cancel_during_generation_returns_at_once_and_closes_the_call(tmp_path):
    """Cancel while the model is streaming: handle returns without waiting for the call, and chat_until sees stop()."""
    llm = StreamLLM()
    a = make(tmp_path, llm)

    def cancel_later():
        assert llm.started.wait(5)  # the call is streaming now
        a.cancel.set()

    threading.Thread(target=cancel_later, daemon=True).start()
    t0 = time.monotonic()
    result = a.handle("zebra facts")  # no prefetch here: this is a plain first call
    elapsed = time.monotonic() - t0
    assert result == ""
    assert elapsed < 2.0  # the call never released; returning at all proves cancel ended the wait, not the stream
    assert llm.closed.wait(2)  # and chat_until saw stop(): its connection closed instead of running to the end
    events = [e["event"] for e in journal(tmp_path)]
    assert "cancelled" in events


def test_reflex_answer_after_a_prefetch_drops_it(tmp_path):
    """The fixed phrase answers without the model; the prefetched first step is dropped and its call closes."""
    llm = StreamLLM()
    tools = {"clock": Tool("clock", "", {}, [], SAFE, lambda: "12:34")}
    a = make(tmp_path, llm, tools)
    a.prefetch("zebra facts")  # a model question started while speech was still forming
    assert llm.started.wait(5)
    pf = a._prefetch  # handle clears the slot at the end; this is the entry to check

    result = a.handle("what time is it")  # the fixed phrase answers straight away, no model call

    assert isinstance(result, str) and not result.startswith("error:")
    assert llm.closed.wait(2)  # the dropped first step ended instead of generating on the server
    assert pf is not None and pf[2].stopped.is_set()
    events = [e["event"] for e in journal(tmp_path)]
    assert "reflex" in events and "answer" in events


def test_window_switch_between_pause_and_end_is_a_miss_that_drops_the_prefetch(tmp_path):
    """The window title is part of the prefetch key: a switch before the sentence ends makes it a miss, and the
    dropped first step's stop flag is set so its streamed call closes instead of running on."""
    front = ["Notepad - Untitled"]
    llm = InstantLLM()
    a = make(tmp_path, llm, front=lambda: front[0])
    a.prefetch("zebra facts")  # prefetched while Notepad was in front
    assert llm.first.wait(5)
    pf = a._prefetch  # handle clears the slot at the end; this is the entry to check

    front[0] = "Chrome"  # the user switched windows before finishing the sentence
    assert a.handle("zebra facts") == "Ok."  # miss: this request runs its own call

    pf_events = [e for e in journal(tmp_path) if e["event"] == "prefetch"]
    assert pf_events and pf_events[0]["hit"] is False
    assert len(llm.calls) == 2  # the prefetch's call plus the real one; a hit would have made only one
    assert pf is not None and pf[2].stopped.is_set()  # the miss dropped it


def test_second_prefetch_stops_the_first_streams_call(tmp_path):
    """A new guess replaces the old one: the replaced call sees stop() on its next line and closes."""
    llm = StreamLLM()
    a = make(tmp_path, llm)
    a.prefetch("alpha")  # the first guess starts streaming
    assert llm.started.wait(5)

    a.prefetch("beta")  # new words before the pause ends: replace it

    assert llm.closed.wait(2)  # the replaced call saw stop() and closed instead of running on
    assert not a._prefetch[2].stopped.is_set()  # the new prefetch is still live, waiting to be used
    llm.release.set()  # end it: a thread left in its sleep loop would run on into the tests that fake time.sleep
    a._prefetch[2].thread.join(5)
    assert not a._prefetch[2].thread.is_alive()


def test_cancel_ends_the_wait_on_a_prefetch_being_awaited(tmp_path):
    """Cancel while handle waits for its own prefetch: the wait ends like a cancelled model call does (None),
    the request reports cancellation, and the awaited streamed call is dropped so it closes too."""
    llm = StreamLLM()
    a = make(tmp_path, llm)
    a.prefetch("zebra facts")
    assert llm.started.wait(5)  # the first step is already streaming

    def cancel_later():
        time.sleep(0.2)  # let handle reach Call.wait first: then the await branch ends the wait
        a.cancel.set()

    threading.Thread(target=cancel_later, daemon=True).start()
    t0 = time.monotonic()
    result = a.handle("zebra facts")  # same words: this request would have reused the prefetch
    elapsed = time.monotonic() - t0
    assert result == ""
    assert elapsed < 2.0  # cancel ended the join wait, not the model's full generation
    assert llm.closed.wait(2)  # the awaited call was dropped and closed as well
    entries = journal(tmp_path)
    events = [e["event"] for e in entries]
    assert "cancelled" in events
    hits = [e["hit"] for e in entries if e["event"] == "prefetch"]
    assert hits and hits[0] is True  # the request did intend to reuse it; cancel ended the wait anyway


def test_fakes_without_chat_until_still_answer(tmp_path):
    """The fallback to plain chat() keeps every existing fake working: one call, one answer."""
    llm = ChatOnlyLLM()
    a = make(tmp_path, llm)
    assert a.handle("zebra facts") == "Ok."
    assert llm.calls == 1


def test_cancel_during_the_second_model_call_after_a_tool_ran(tmp_path):
    """Cancel while the follow-up call streams, after the tool ran: handle returns at once and that call closes."""
    llm = ToolThenBlockLLM()
    tools = {"clock": Tool("clock", "", {}, [], SAFE, lambda: "12:34")}
    a = make(tmp_path, llm, tools)

    def cancel_later():
        assert llm.second_started.wait(5)  # the tool ran and the follow-up call is streaming now
        a.cancel.set()

    threading.Thread(target=cancel_later, daemon=True).start()
    t0 = time.monotonic()
    result = a.handle("please tell me the current time")  # not a fixed phrase: this request goes to the model
    elapsed = time.monotonic() - t0
    assert result == ""
    assert elapsed < 2.0  # the call never released; returning proves cancel ended the wait, not the stream
    assert llm.calls == 2  # the tool-call step and the cancelled follow-up: no third call after the cancel
    assert llm.closed.wait(2)  # the follow-up saw stop(): its connection closed instead of running to the end
    events = [e["event"] for e in journal(tmp_path)]
    assert "tool" in events and "cancelled" in events


def test_thread_exception_gives_the_same_answer_as_a_chat_error(tmp_path):
    """An error in the model thread is re-raised where the call would have raised it: same answer, same journal."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = make(tmp_path / "a", BrokenLLM())
    streamed = a.handle("zebra facts")
    b = make(tmp_path / "b", BrokenChatLLM())  # the same failure from plain chat(), the way fakes did before
    plain = b.handle("zebra facts")

    assert streamed == "I can't reach the model in LM Studio right now. Try again in a moment."
    assert plain == streamed  # literally what self.llm.chat raising gave before the call moved into a thread
    for path in ("a", "b"):
        events = [e["event"] for e in journal(tmp_path / path)]
        assert "llm_error" in events and "answer" not in events


def test_prefetch_hit_reuses_the_reply_and_never_sets_its_stop_flag(tmp_path):
    """A hit uses the prefetched call as this request's answer: one streamed call total, stop flag left clear."""
    llm = InstantLLM()
    a = make(tmp_path, llm)
    a.prefetch("zebra facts")
    assert llm.first.wait(5)  # the guessed first step has run
    pf = a._prefetch  # handle clears the slot at the end; this is the entry to check

    assert a.handle("zebra facts") == "Ok."  # the prefetched reply answers this request
    assert len(llm.calls) == 1  # one streamed call total: reused, not paid for again
    assert pf is not None and not pf[2].stopped.is_set()  # a hit uses the call; its stop flag stays clear


def test_next_request_after_a_cancel_has_valid_history(tmp_path):
    """A cancel mid-turn leaves every assistant tool call with its tool message: the next request reads it fine."""
    llm = ToolThenBlockLLM()
    tools = {"clock": Tool("clock", "", {}, [], SAFE, lambda: "12:34")}
    a = make(tmp_path, llm, tools)

    def cancel_later():
        assert llm.second_started.wait(5)  # the tool ran and the follow-up call is streaming now
        a.cancel.set()

    threading.Thread(target=cancel_later, daemon=True).start()
    assert a.handle("please tell me the current time") == ""  # not a fixed phrase: this request goes to the model

    calls = [tc["id"] for m in a.messages if m.get("role") == "assistant" for tc in m.get("tool_calls", [])]
    results = [m["tool_call_id"] for m in a.messages if m.get("role") == "tool"]
    assert calls and sorted(calls) == sorted(results)  # every call answered by its tool message, nothing dangling

    a.llm = InstantLLM()  # the next request sends this very history to the model: it must answer normally
    assert a.handle("zebra facts") == "Ok."


def test_the_call_keeps_its_own_history_when_the_turn_ends_first():
    """After a cancel the agent writes on while the thread may still be busy: that must not reach the request."""
    go, seen = threading.Event(), []

    class SlowStart:
        def chat(self, messages, tools):
            assert go.wait(5)  # the thread reads the messages only after the agent's list has changed
            seen.extend(messages)
            return Reply("Ok.", [], {"role": "assistant", "content": "Ok."})

    history = [{"role": "user", "content": "first"}]
    call = Call(SlowStart(), history, [])
    history.append({"role": "assistant", "content": "(cancelled by the user)"})
    go.set()
    assert call.wait(threading.Event()) is not None
    assert seen == [{"role": "user", "content": "first"}]
