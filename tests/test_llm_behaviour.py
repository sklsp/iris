"""Behavioural tests for iris/llm.py: the OpenAI-compatible chat client.

The network is faked by replacing urllib.request.urlopen with a recorder that
returns canned JSON payloads, so every test asserts on the exact request body
sent and the exact Reply parsed back. No server, no model, no internet.
"""
import io
import json
import os

import pytest

import iris.llm as llm
from iris.llm import LMStudio, Reply, ToolCall, effective_model


class FakeResponse:
    def __init__(self, payload):
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self):
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _fake_urlopen(monkeypatch, payload):
    """Replace urllib.request.urlopen; record (request, timeout) and serve one canned payload."""
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen["request"] = request
        seen["timeout"] = timeout
        return FakeResponse(payload)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    return seen


def test_init_builds_chat_completions_url_and_stores_model_and_timeout():
    lm = LMStudio(base_url="http://host:1234/v1/", model="m-1", timeout=5)
    assert lm.url == "http://host:1234/v1/chat/completions"
    assert lm.model == "m-1"
    assert lm.timeout == 5

    default = LMStudio()
    assert default.url.endswith("/chat/completions")
    assert default.model is None
    assert default.timeout == 300


def test_model_none_resolves_effective_model_but_explicit_wins(monkeypatch):
    monkeypatch.setenv("IRIS_MODEL", "env-model")
    assert LMStudio()._model() == "env-model"
    assert LMStudio(model="fixed")._model() == "fixed"


def test_effective_model_returns_the_resolved_id(monkeypatch):
    monkeypatch.setenv("IRIS_MODEL", "abc-123")
    assert effective_model() == "abc-123"


def test_read_settings_parses_once_until_the_file_changes(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"model": "first"}), encoding="utf-8")
    monkeypatch.setenv("IRIS_SETTINGS", str(path))
    llm._cache = None  # a previous test may have cached another file
    real_load = json.load
    calls = []

    def counting(f):
        calls.append(1)
        return real_load(f)

    monkeypatch.setattr(json, "load", counting)
    first = llm.read_settings()
    second = llm.read_settings()
    assert first == {"model": "first"} and second is not first  # callers get a copy
    assert calls == [1]  # the second call hit the cache


def test_read_settings_reads_again_when_the_file_changes(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"model": "aaaa"}), encoding="utf-8")
    monkeypatch.setenv("IRIS_SETTINGS", str(path))
    llm._cache = None
    assert llm.read_settings()["model"] == "aaaa"
    path.write_text(json.dumps({"model": "bbbb"}), encoding="utf-8")  # same size...
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))  # ...so only the mtime changes
    assert llm.read_settings()["model"] == "bbbb"


def test_a_caller_changing_the_dict_does_not_change_the_next_result(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"model": "first"}), encoding="utf-8")
    monkeypatch.setenv("IRIS_SETTINGS", str(path))
    llm._cache = None
    got = llm.read_settings()
    got["model"] = "tampered"
    assert llm.read_settings() == {"model": "first"}  # the cache holds its own dict


def test_a_caller_changing_a_nested_value_does_not_change_the_next_result(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"model": "first", "extra": ["a"]}), encoding="utf-8")
    monkeypatch.setenv("IRIS_SETTINGS", str(path))
    llm._cache = None
    got = llm.read_settings()
    got["extra"].append("x")  # a caller may change what it gets...
    assert llm.read_settings()["extra"] == ["a"]  # ...but the cache keeps its own list, so later reads are untouched


def test_chat_sends_full_body_and_parses_plain_text_reply(monkeypatch):
    seen = _fake_urlopen(
        monkeypatch, {"choices": [{"message": {"content": "hello there"}}]}
    )
    lm = LMStudio(base_url="http://h:1/v1", model="fixed-model", timeout=5)

    reply = lm.chat([{"role": "user", "content": "hi"}], [])

    assert isinstance(reply, Reply)
    assert reply.text == "hello there"
    assert reply.calls == []
    assert reply.raw == {"role": "assistant", "content": "hello there"}

    req = seen["request"]
    assert req.full_url == "http://h:1/v1/chat/completions"
    assert dict(req.header_items()) == {"Content-type": "application/json"}
    assert json.loads(req.data.decode("utf-8")) == {
        "model": "fixed-model",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [],
        "temperature": 0.3,
        "max_tokens": 8192, "reasoning_effort": "none",
    }
    assert seen["timeout"] == 5


def test_chat_parses_tool_calls_with_json_arguments(monkeypatch):
    tool_call = {
        "id": "c1",
        "function": {"name": "open_app", "arguments": "{\"app\": \"notepad\"}"},
    }
    _fake_urlopen(
        monkeypatch,
        {"choices": [{"message": {"content": None, "tool_calls": [tool_call]}}]},
    )
    lm = LMStudio(base_url="http://h:1/v1", model="m")

    reply = lm.chat([], [])

    assert reply.text == ""  # content was null
    assert reply.calls == [ToolCall(id="c1", name="open_app", args={"app": "notepad"})]
    assert reply.raw["tool_calls"] == [tool_call]
    assert reply.raw["content"] == ""


def test_chat_keeps_unparsed_arguments_when_json_is_broken(monkeypatch):
    tool_call = {
        "id": "c2",
        "function": {"name": "trash_file", "arguments": "{not json"},
    }
    _fake_urlopen(
        monkeypatch,
        {"choices": [{"message": {"content": None, "tool_calls": [tool_call]}}]},
    )
    lm = LMStudio(base_url="http://h:1/v1", model="m")

    reply = lm.chat([], [])

    assert reply.calls == [ToolCall(id="c2", name="trash_file", args={"_unparsed": "{not json"})]


def test_chat_defaults_missing_arguments_to_empty_dict(monkeypatch):
    tool_call = {"id": "c3", "function": {"name": "say"}}  # no arguments key at all
    _fake_urlopen(
        monkeypatch,
        {"choices": [{"message": {"content": None, "tool_calls": [tool_call]}}]},
    )
    lm = LMStudio(base_url="http://h:1/v1", model="m")

    reply = lm.chat([], [])

    assert reply.calls == [ToolCall(id="c3", name="say", args={})]


def test_chat_raises_when_the_model_ran_out_of_tokens_before_answering(monkeypatch):
    _fake_urlopen(monkeypatch, {"choices": [{"finish_reason": "length", "message": {"content": ""}}]})
    with pytest.raises(ValueError, match="ran out of tokens"):
        LMStudio(base_url="http://h:1/v1", model="m").chat([], [])


def test_chat_keeps_a_cut_off_reply_that_still_has_text(monkeypatch):
    _fake_urlopen(monkeypatch, {"choices": [{"finish_reason": "length", "message": {"content": "Half an ans"}}]})
    assert LMStudio(base_url="http://h:1/v1", model="m").chat([], []).text == "Half an ans"


def test_see_and_locate_send_the_image_and_parse_the_point(monkeypatch):
    import base64

    from iris import llm

    seen = _fake_urlopen(monkeypatch, {"choices": [{"message": {"content": ' {"x": 626, "y": 156.5} '}}]})
    assert llm.locate(b"PNG", "the Eject button") == "626,156.5"
    body = json.loads(seen["request"].data)
    parts = body["messages"][0]["content"]
    assert "the Eject button" in parts[0]["text"]
    assert parts[1]["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(b"PNG").decode()
    _fake_urlopen(monkeypatch, {"choices": [{"message": {"content": '{"x": null, "y": null}'}}]})
    assert llm.locate(b"PNG", "a unicorn") == ""
    _fake_urlopen(monkeypatch, {"choices": [{"message": {"content": '{"x": 1500, "y": 10}'}}]})
    assert llm.locate(b"PNG", "off the edge") == ""
    seen = _fake_urlopen(monkeypatch, {"choices": [{"message": {"content": " Notepad is open. "}}]})
    assert llm.see(b"PNG", "what is open?") == "Notepad is open."
    assert json.loads(seen["request"].data)["messages"][0]["content"][0]["text"].endswith("Question: what is open?")


def test_read_settings_reads_a_replaced_file_of_the_same_size_and_time(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"model": "aaaa"}), encoding="utf-8")
    monkeypatch.setenv("IRIS_SETTINGS", str(path))
    llm._cache = None
    stamp = path.stat().st_mtime_ns
    assert llm.read_settings() == {"model": "aaaa"}
    tmp = tmp_path / "settings.json.tmp"  # the settings page saves through a temp file and Path.replace
    tmp.write_text(json.dumps({"model": "bbbb"}), encoding="utf-8")
    tmp.replace(path)
    os.utime(path, ns=(stamp, stamp))
    assert llm.read_settings() == {"model": "bbbb"}


def test_settings_json_that_is_a_list_means_no_choice(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps([1, 2]), encoding="utf-8")
    monkeypatch.setenv("IRIS_SETTINGS", str(path))
    llm._cache = None  # a previous test may have cached another file
    assert llm.read_settings() == {}
