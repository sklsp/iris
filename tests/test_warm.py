"""Tests for Agent.warm: the model server reads the prompt while the user is still speaking their request."""

import io
import json
import threading
import time
from types import SimpleNamespace
from typing import Any, cast

import pytest

from iris.__main__ import warm_when_loaded  # imported before conftest replaces it
from iris.agent import SLOT_SECONDS, Agent, Journal
from iris.llm import LMStudio, Reply
from iris.tools import SAFE, Tool


class WarmLLM:
    """Records what it was asked, in order; the warm-up blocks until the test opens the gate."""

    def __init__(self, fails=False):
        self.log: list[tuple[str, Any]] = []
        self.gate = threading.Event()
        self.fails = fails

    def warm(self, messages, tools):
        self.log.append(("warm", messages))
        assert self.gate.wait(5), "the test never opened the gate"
        self.log.append(("warmed", tools))
        if self.fails:
            raise OSError("LM Studio is not running")

    def chat_until(self, messages, tools, stop):
        self.log.append(("chat", [dict(m) for m in messages]))
        return Reply("Klaar.", [], {"role": "assistant", "content": "Klaar."})

    def steps(self):
        return [name for name, _ in self.log]


def make(tmp_path, llm) -> Agent:
    tools = {"status": Tool("status", "", {}, [], SAFE, lambda: "ok")}
    return Agent(llm, lambda q: True, Journal(tmp_path / "j.jsonl"), tools, foreground=lambda: "")


def warming(agent: Agent) -> threading.Thread:
    assert agent._ahead is not None
    return agent._ahead


def test_a_request_waits_for_the_warm_up_and_shares_its_prompt(tmp_path):
    llm = WarmLLM()
    agent = make(tmp_path, llm)
    agent.warm()
    threading.Timer(0.15, llm.gate.set).start()
    assert agent.handle("doe iets") == "Klaar."
    assert llm.steps() == ["warm", "warmed", "chat"]
    # only the last message may differ, or the server could not reuse what it just read
    assert llm.log[0][1][:-1] == llm.log[2][1][:-1]
    assert llm.log[1][1] == [t.schema() for t in agent.tools.values()]


def test_the_warm_up_carries_the_conversation_and_changes_nothing_in_it(tmp_path):
    llm = WarmLLM()
    llm.gate.set()
    agent = make(tmp_path, llm)
    agent.handle("eerste")
    before = list(agent.messages)
    agent.warm()
    warming(agent).join(5)
    assert agent.messages == before
    assert llm.log[-2][1][1:-1] == before[1:]


def test_an_early_step_waits_for_the_warm_up_too(tmp_path):
    llm = WarmLLM()
    agent = make(tmp_path, llm)
    agent.warm()
    agent.prefetch("doe iets")
    time.sleep(0.1)
    assert llm.steps() == ["warm"]
    llm.gate.set()
    assert agent.handle("doe iets") == "Klaar."
    assert llm.steps() == ["warm", "warmed", "chat"]


def test_an_early_step_dropped_during_the_warm_up_never_reaches_the_model(tmp_path):
    llm = WarmLLM()
    agent = make(tmp_path, llm)
    agent.warm()
    agent.prefetch("doe")
    dropped = agent._prefetch
    assert dropped is not None
    agent.prefetch("doe iets")
    llm.gate.set()
    dropped[2].thread.join(5)
    agent.handle("doe iets")
    assert llm.steps() == ["warm", "warmed", "chat"]


@pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_failed_warm_up_is_silent_and_the_request_still_runs(tmp_path):
    llm = WarmLLM(fails=True)
    llm.gate.set()
    agent = make(tmp_path, llm)
    agent.warm()
    assert agent.handle("doe iets") == "Klaar."


def test_a_cancel_does_not_wait_for_the_warm_up(tmp_path):
    llm = WarmLLM()
    agent = make(tmp_path, llm)
    agent.warm()
    threading.Timer(0.1, agent.cancel.set).start()
    assert agent.handle("doe iets") == ""  # answered while the gate is still closed
    llm.gate.set()


def test_one_warm_up_at_a_time_and_none_during_a_request(tmp_path):
    llm = WarmLLM()
    agent = make(tmp_path, llm)
    agent.warm()
    agent.warm()
    llm.gate.set()
    warming(agent).join(5)
    agent._busy = True  # as while a request asks its yes/no question
    agent.warm()
    warming(agent).join(5)
    assert llm.steps() == ["warm", "warmed"]


def test_an_llm_without_a_warm_up_is_left_alone(tmp_path):
    class Plain:
        def chat(self, messages, tools):
            return Reply("Klaar.", [], {"role": "assistant", "content": "Klaar."})

    agent = make(tmp_path, Plain())
    agent.warm()
    assert agent._ahead is None


def test_warm_asks_for_one_token_with_the_same_tools(monkeypatch):
    sent = []

    def urlopen(req, timeout):
        sent.append(json.loads(req.data))
        return io.BytesIO(b"{}")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    LMStudio("http://x/v1", model="m").warm([{"role": "user", "content": "..."}], [{"t": 1}])
    assert sent[0]["max_tokens"] == 1 and sent[0]["tools"] == [{"t": 1}] and sent[0]["reasoning_effort"] == "none"


def test_a_new_call_waits_until_the_dropped_one_has_really_ended(tmp_path):
    """The dropped early guess holds the slot with the cached prompt until it stops; a call sent before that would
    land on a cold one."""
    log, started, ended = [], [], []

    class Streaming:
        def chat_until(self, messages, tools, stop):
            text = messages[-1]["content"]
            log.append("start " + text)
            started.append(time.monotonic())
            while text == "doe" and not stop():
                time.sleep(0.01)
            log.append(f"end {text}")
            ended.append(time.monotonic())
            return Reply("Klaar.", [], {"role": "assistant", "content": "Klaar."})

    agent = make(tmp_path, Streaming())
    agent.prefetch("doe")
    time.sleep(0.05)
    assert agent.handle("doe iets") == "Klaar."
    assert log == ["start doe", "end doe", "start doe iets", "end doe iets"]
    assert started[1] - ended[0] >= SLOT_SECONDS * 0.9  # closing the connection takes the server a moment


def test_an_llm_that_can_not_stop_early_is_not_waited_for(tmp_path):
    gate = threading.Event()

    class Plain:
        def chat(self, messages, tools):
            if messages[-1]["content"] == "doe":
                gate.wait(5)
            return Reply("Klaar.", [], {"role": "assistant", "content": "Klaar."})

    agent = make(tmp_path, Plain())
    agent.prefetch("doe")
    assert agent.handle("doe iets") == "Klaar."
    assert not gate.is_set() and agent._prefetch is None
    gate.set()


def test_a_stuck_call_does_not_block_every_later_request(tmp_path, monkeypatch):
    monkeypatch.setattr("iris.agent.AHEAD_SECONDS", 0.1)
    llm = WarmLLM()
    agent = make(tmp_path, llm)
    agent.warm()
    start = time.monotonic()
    assert agent.handle("doe iets") == "Klaar."  # the gate is still closed
    assert time.monotonic() - start < 2
    llm.gate.set()


@pytest.mark.parametrize(("payload", "warmed"), [
    ({"reachable": True, "models": [{"id": "mine", "state": "loaded"}]}, 1),
    ({"reachable": True, "models": [{"id": "mine", "state": "not-loaded"}, {"id": "other", "state": "loaded"}]}, 0),
    ({"reachable": True, "models": [{"id": "mine", "state": None}]}, 0),  # a server that does not say: leave it alone
    ({"reachable": False}, 0),
])
def test_starting_iris_warms_a_loaded_model_and_never_loads_one(monkeypatch, payload, warmed):
    calls = []
    monkeypatch.setenv("IRIS_MODEL", "mine")
    monkeypatch.setattr("iris.dashboard.lmstudio_payload", lambda: payload)
    warm_when_loaded(cast(Agent, SimpleNamespace(warm=lambda: calls.append(1))))
    assert len(calls) == warmed


def test_a_broken_model_list_does_not_stop_the_start(monkeypatch):
    def broken():
        raise RuntimeError("no")

    monkeypatch.setattr("iris.dashboard.lmstudio_payload", broken)
    warm_when_loaded(cast(Agent, None))
