"""Tests for LMStudio.chat_until, the streamed chat that stop() can end (item P1).

A real http.server on 127.0.0.1 port 0 in a thread plays the model and writes canned server-sent events line by
line, so urllib reads them over a live socket exactly as it does against LM Studio: no mocked urlopen, no
internet, and every expected value is literal."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError

import pytest

from iris.llm import LMStudio, Stopped, ToolCall


def _sse(obj) -> str:
    """One SSE data line carrying obj as JSON."""
    return "data: " + json.dumps(obj)


def _delta(**fields) -> str:
    """One SSE chunk with the given delta fields and no finish_reason."""
    return _sse({"choices": [{"delta": dict(fields)}]})


def _finish(reason: str) -> str:
    """One SSE chunk that only carries the finish_reason."""
    return _sse({"choices": [{"delta": {}, "finish_reason": reason}]})


def _make_handler(state):
    """A POST handler that plays the model: it records each request body, then writes the canned lines with a
    pause between them. A write that fails means the client closed the connection (a stop); that is counted."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            state["requests"].append(json.loads(self.rfile.read(length) or b"{}"))
            if state["status"] != 200:
                body = json.dumps({"error": {"message": "bad request"}}).encode()
                self.send_response(state["status"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for line in state["lines"]:
                try:
                    self.wfile.write(line.encode("utf-8") + b"\n")
                    self.wfile.flush()
                except OSError:
                    # the client closed the connection; this failure is what the stop test looks for
                    state["write_errors"] += 1
                    state["failed"].set()
                    return
                if state["pace"]:
                    time.sleep(state["pace"])

        def log_message(self, *args):
            pass  # keep the pytest output clean

    return Handler


@pytest.fixture
def model_server():
    """start(lines, pace=0.0, status=200) runs one fake model on 127.0.0.1 port 0 and returns (state, base_url)."""
    servers = []

    def start(lines, pace=0.0, status=200):
        state = {"lines": list(lines), "pace": pace, "status": status, "requests": [],
                 "write_errors": 0, "failed": threading.Event()}
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        port = srv.server_address[1]
        return state, f"http://127.0.0.1:{port}/v1"
    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def test_chat_until_sends_the_streamed_body_and_joins_three_text_pieces(model_server):
    lines = [
        "",  # a blank keep-alive line carries nothing
        ": keep-alive comment",  # neither does an SSE comment
        "event: message",  # nor any other SSE field than data:
        _sse({"choices": []}),  # and no chunk with an empty choices list either
        _delta(content="One "),
        "",
        _delta(content="Two "),
        _delta(content="Three "),
        _finish("stop"),
        "data: [DONE]",
    ]
    state, url = model_server(lines)

    reply = LMStudio(base_url=url, model="fixed-model", timeout=5).chat_until(
        [{"role": "user", "content": "hi"}], [], lambda: False)

    assert reply.text == "One Two Three "  # the pieces are joined as they came, trailing space included
    assert reply.calls == []
    assert reply.raw == {"role": "assistant", "content": "One Two Three "}
    assert state["requests"] == [{
        "model": "fixed-model",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [],
        "temperature": 0.3,
        "max_tokens": 8192, "reasoning_effort": "none",
        "stream": True,
    }]


def test_chat_until_merges_two_tool_calls_whose_arguments_arrive_interleaved(model_server):
    lines = [
        _delta(tool_calls=[{"index": 0, "id": "call_a", "function": {"name": "open_app", "arguments": ""}}]),
        _delta(tool_calls=[{"index": 1, "id": "call_b", "function": {"name": "type_text", "arguments": ""}},
                           {"index": 0, "function": {"arguments": '{"app":'}}]),
        _delta(tool_calls=[{"index": 1, "function": {"arguments": '{"text":'}},
                           {"index": 0, "function": {"arguments": ' "Calculator"}'}}]),
        _delta(tool_calls=[{"index": 1, "function": {"arguments": '"hi"}'}}]),
        _finish("tool_calls"),
        "data: [DONE]",
    ]
    _state, url = model_server(lines)

    reply = LMStudio(base_url=url, model="m").chat_until([], [], lambda: False)

    assert reply.text == ""  # no content piece came at all
    assert reply.calls == [ToolCall(id="call_a", name="open_app", args={"app": "Calculator"}),
                           ToolCall(id="call_b", name="type_text", args={"text": "hi"})]
    assert reply.raw == {"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_a", "type": "function", "function": {"name": "open_app", "arguments": '{"app": "Calculator"}'}},
        {"id": "call_b", "type": "function", "function": {"name": "type_text", "arguments": '{"text":"hi"}'}},
    ]}


def test_chat_until_ignores_reasoning_content(model_server):
    lines = [
        _delta(reasoning_content="let me think"),
        _delta(reasoning_content=" and more thinking", content="ok"),
        _finish("stop"),
        "data: [DONE]",
    ]
    _state, url = model_server(lines)

    reply = LMStudio(base_url=url, model="m").chat_until([], [], lambda: False)

    assert reply.text == "ok"  # only the content pieces count, the reasoning never shows up anywhere
    assert reply.raw == {"role": "assistant", "content": "ok"}


def test_chat_until_ends_on_done_even_without_a_finish_reason(model_server):
    _state, url = model_server([_delta(content="Hello"), "data: [DONE]"])

    reply = LMStudio(base_url=url, model="m").chat_until([], [], lambda: False)

    assert reply.text == "Hello"


def test_chat_until_raises_on_an_error_chunk(model_server):
    _state, url = model_server([_sse({"error": {"message": "context length exceeded"}})])

    with pytest.raises(ValueError) as excinfo:
        LMStudio(base_url=url, model="m").chat_until([], [], lambda: False)
    assert str(excinfo.value) == "context length exceeded"


def test_chat_until_raises_when_the_stream_is_cut_off(model_server):
    _state, url = model_server([_delta(content="Half an ans")])  # the connection ends here, no finish and no DONE

    with pytest.raises(ValueError) as excinfo:
        LMStudio(base_url=url, model="m").chat_until([], [], lambda: False)
    assert str(excinfo.value) == "the model's answer was cut off"


def test_chat_until_keeps_the_length_rule(model_server):
    _state, url = model_server([_finish("length"), "data: [DONE]"])
    with pytest.raises(ValueError) as excinfo:
        LMStudio(base_url=url, model="m").chat_until([], [], lambda: False)
    assert str(excinfo.value) == "the model ran out of tokens while thinking"

    _state2, url2 = model_server([_delta(content="Half an ans"), _finish("length"), "data: [DONE]"])
    reply = LMStudio(base_url=url2, model="m").chat_until([], [], lambda: False)
    assert reply.text == "Half an ans"  # a cut-off reply that still has text is kept, as in chat


def test_chat_until_raises_http_error_on_a_400(model_server):
    _state, url = model_server([], status=400)

    with pytest.raises(HTTPError) as excinfo:
        LMStudio(base_url=url, model="m").chat_until([], [], lambda: False)
    assert excinfo.value.code == 400


def test_chat_until_stop_after_two_chunks_closes_the_connection(model_server):
    lines = [_delta(content="a"), _delta(content="b"), _delta(content="c")]
    # the server keeps writing slowly; after the client stops it must see its next writes fail
    lines += [_delta(content="more")] * 60
    state, url = model_server(lines, pace=0.05)

    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return calls["n"] > 2  # True from the third call on: chunks a and b were processed, c never is

    with pytest.raises(Stopped):
        LMStudio(base_url=url, model="m").chat_until([], [], stop)

    assert calls["n"] == 3
    assert state["failed"].wait(5), "the server never saw a failed write"
    assert state["write_errors"] == 1  # the handler stops writing at its first failure


def test_a_refusal_inside_the_stream_carries_its_status_code(model_server):
    # LM Studio's own words for a context that is too long: HTTP 200, then this error inside the stream
    detail = ('Engine protocol predict request returned 400: {"error":{"code":400,"message":"request (70288 tokens) '
              'exceeds the available context size (65536 tokens), try increasing it"}}')
    _state, url = model_server([_sse({"error": {"message": detail}})])

    with pytest.raises(ValueError) as excinfo:
        LMStudio(base_url=url, model="m").chat_until([], [], lambda: False)
    assert getattr(excinfo.value, "code", None) == 400  # what makes the agent drop older turns and try again
