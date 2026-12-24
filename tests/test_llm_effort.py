"""The thinking level goes along as reasoning_effort, and a server that does not know the field still works.

A real http.server on 127.0.0.1 port 0 plays the model server. LM Studio answers HTTP 400 to a level it does not
support, also when the request asks for a stream; `refuse` makes this server do the same."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.error import HTTPError

import pytest

from iris import llm


@pytest.fixture
def server():
    state: dict[str, Any] = {"bodies": [], "refuse": False, "status": 200, "text": '{"x": 5, "y": 6}'}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["bodies"].append(body)
            status = 400 if state["refuse"] and "reasoning_effort" in body else state["status"]
            if status != 200:
                out = b'{"error": {"message": "no"}}'
            elif body.get("stream"):
                chunk = {"choices": [{"delta": {"content": state["text"]}, "finish_reason": "stop"}]}
                out = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
            else:
                out = json.dumps({"choices": [{"message": {"content": state["text"]}}]}).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    yield state
    httpd.shutdown()
    httpd.server_close()


ASKS = {
    "chat": lambda url: llm.LMStudio(url, "m", 5).chat([], []).text,
    "chat_until": lambda url: llm.LMStudio(url, "m", 5).chat_until([], [], lambda: False).text,
    "locate": lambda url: llm.locate(b"PNG", "the button", url, 5),
}


@pytest.fixture(params=ASKS)
def ask(request, monkeypatch):
    monkeypatch.setattr(llm, "effective_model", lambda: "m")
    return ASKS[request.param]


def test_the_model_is_asked_not_to_think(server, ask):
    assert ask(server["url"])
    assert [b["reasoning_effort"] for b in server["bodies"]] == ["none"]


def test_a_server_without_the_field_is_asked_once_more_without_it(server, ask):
    server["refuse"] = True
    assert ask(server["url"])
    first, second = server["bodies"]
    assert first.pop("reasoning_effort") == "none"
    assert first == second


def test_a_400_for_another_reason_reaches_the_caller(server, ask):
    server["status"] = 400  # such as a context that is too long: the agent drops older turns on it
    with pytest.raises(HTTPError) as err:
        ask(server["url"])
    assert err.value.code == 400
    assert len(server["bodies"]) == 2


def test_another_error_is_not_tried_again(server, ask):
    server["status"] = 500
    with pytest.raises(HTTPError):
        ask(server["url"])
    assert len(server["bodies"]) == 1


def test_a_stop_still_ends_the_stream_after_the_second_request(server):
    server["refuse"] = True
    with pytest.raises(llm.Stopped):
        llm.LMStudio(server["url"], "m", 5).chat_until([], [], lambda: True)
    assert len(server["bodies"]) == 2


def test_looking_follows_the_thinking_setting(server, monkeypatch):
    monkeypatch.setattr(llm, "effective_model", lambda: "m")
    server["text"] = "A red circle."
    assert llm.see(b"PNG", "what is it?", server["url"], 5) == "A red circle."
    monkeypatch.setenv("IRIS_THINKING", "default")
    llm.see(b"PNG", "what is it?", server["url"], 5)
    assert [b.get("reasoning_effort") for b in server["bodies"]] == ["none", None]


@pytest.mark.parametrize(("setting", "sent"), [("low", "low"), ("HIGH", "high"), ("default", None), ("loads", "none")])
def test_the_thinking_setting_decides_what_is_sent(server, monkeypatch, setting, sent):
    monkeypatch.setenv("IRIS_THINKING", setting)
    llm.LMStudio(server["url"], "m", 5).chat([], [])
    assert server["bodies"][0].get("reasoning_effort") == sent
