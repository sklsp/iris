"""Tests for iris/reflex.py and the reflex path through Agent: exact phrases answered without the model."""

import ctypes
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from iris.agent import Agent, Journal
from iris.llm import LMStudio, Reply
from iris.reflex import answer, foreground_title, match
from iris.tools import SAFE, TOOLS, Tool


def tool(name: str, fn: Callable[..., str]) -> Tool:
    return Tool(name, "", {}, [], SAFE, fn)


class NoModel:
    """A reflex never reaches the model; if one ever does, this raises and the test fails loudly."""

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> None:
        raise AssertionError("the model was called for a reflex")


def events_in(path: Path) -> list[str]:
    return [json.loads(line)["event"] for line in path.read_text(encoding="utf-8").splitlines()]


def test_exact_phrases_map_to_their_tools():
    assert match("what time is it", lambda: "") == ("clock", {})
    assert match("What Time Is It?", lambda: "") == ("clock", {})
    assert match("  hoe laat is het! ", lambda: "") == ("clock", {})
    assert match("Wie spät ist es.", lambda: "") == ("clock", {})
    assert match("Pauze.", lambda: "") == ("media_key", {"key": "play_pause"})  # a spoken full stop and stray spaces
    assert match("  PAUZE ", lambda: "") == ("media_key", {"key": "play_pause"})


def test_scroll_phrases_take_the_window_in_front():
    asked = []

    def foreground() -> str:
        asked.append(1)
        return "Notepad"

    assert match("Scroll down.", foreground) == ("scroll", {"direction": "down", "window": "Notepad"})
    assert match("hochscrollen", foreground) == ("scroll", {"direction": "up", "window": "Notepad"})
    assert len(asked) == 2


def test_media_phrases_never_ask_which_window_is_in_front():
    asked = []

    def foreground() -> str:
        asked.append(1)
        return ""

    assert match("louder", foreground) == ("media_key", {"key": "volume_up"})
    assert match("geluid uit", foreground) == ("media_key", {"key": "mute"})
    assert not asked


def test_only_exact_phrases_are_reflexes():
    texts = ("what time is it please", "whats the time?", "scroll down slowly", "play some music",
             "pauze de muziek en open Spotify", "scroll naar beneden in Word")
    for text in texts:
        assert match(text, lambda: "") is None  # sentences that merely mention a reflex are left to the model


def test_a_scroll_without_a_window_in_front_goes_to_the_model():
    assert match("scroll up", lambda: "") is None


def test_each_match_hands_out_fresh_arguments():
    hit = match("scroll down", lambda: "Notepad")
    assert hit is not None
    _name, args = hit
    args["direction"] = "up"
    assert match("scroll down", lambda: "Notepad") == ("scroll", {"direction": "down", "window": "Notepad"})


def test_the_clock_answer_is_spoken_in_the_users_language():
    result = "De tijd is 09:41 op zondag."
    assert answer("clock", result, "en") == "It is 09:41."
    assert answer("clock", result, "nl") == "Het is 09:41."
    assert answer("clock", result, "de") == "Es ist 09:41."
    assert answer("clock", result, "fr") == "Il est 09:41."
    assert answer("clock", result, "es") == "Son las 09:41."
    assert answer("clock", "Sunday 1 November 2026, 14:05, week 44", "nl") == "Het is 14:05."


def test_an_unknown_language_falls_back_to_english_and_other_tools_say_nothing():
    assert answer("clock", "the time is 7:05 now", "xx") == "It is 7:05."
    assert answer("scroll", "scrolled down in Notepad", "en") == ""


def test_a_clock_result_without_a_time_is_passed_through_as_it_is():
    assert answer("clock", "the clock could not be read", "en") == "the clock could not be read"


def test_a_reflex_answers_without_the_model_and_is_journaled(tmp_path):
    def clock() -> str:
        return "Zondag 21 december 2026, 09:41"

    agent = Agent(cast(LMStudio, NoModel()), lambda q: True, Journal(tmp_path / "j.jsonl"),
                  {"clock": tool("clock", clock)})
    assert agent.handle("what time is it") == "It is 09:41."
    events = events_in(tmp_path / "j.jsonl")
    assert events == ["request", "reflex", "tool", "tool_timing", "answer", "timing"]


def test_hoe_laat_is_het_answers_in_dutch_without_the_model(tmp_path):
    """A short Dutch phrase falls below the language detector's threshold, so the reflex table itself says Dutch."""

    def clock() -> str:
        return "Zondag 1 november 2026, 14:05"

    agent = Agent(cast(LMStudio, NoModel()), lambda q: True, Journal(tmp_path / "j.jsonl"),
                  {"clock": tool("clock", clock)})
    assert agent.handle("hoe laat is het") == "Het is 14:05."


def test_a_scroll_reflex_scrolls_the_front_window_and_says_nothing(tmp_path):
    ran = []

    def scroll(**kw) -> str:
        ran.append(kw)
        return "scrolled"

    agent = Agent(cast(LMStudio, NoModel()), lambda q: True, Journal(tmp_path / "j.jsonl"),
                  {"scroll": tool("scroll", scroll)}, foreground=lambda: "Notepad")
    assert agent.handle("Scroll down.") == ""
    assert ran == [{"direction": "down", "window": "Notepad"}]


def test_a_reflex_whose_tool_is_not_installed_goes_to_the_model(tmp_path):
    class ScriptedLLM:
        def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
            return Reply("It is tea o'clock.", [], {"role": "assistant", "content": "It is tea o'clock."})

    agent = Agent(cast(LMStudio, ScriptedLLM()), lambda q: True, Journal(tmp_path / "j.jsonl"), {})
    assert agent.handle("what time is it") == "It is tea o'clock."



def test_a_reflex_never_skips_a_question_when_its_tool_asks_first(tmp_path):
    # A registry where media_key asks first (CONFIRM): the reflex must not run it straight away, so the request goes
    # to the model and the tool only ever runs through the normal confirm path.
    from iris.tools import CONFIRM

    ran: list[dict[str, Any]] = []
    def press(**kw: Any) -> str:
        ran.append(kw)
        return "pressed"

    tools = {"media_key": Tool("media_key", "", {}, [], CONFIRM, press)}
    seen: list[str] = []

    class ScriptedLLM:
        def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
            seen.append(messages[-1]["content"])
            return Reply("Ok.", [], {"role": "assistant", "content": "Ok."})

    agent = Agent(cast(LMStudio, ScriptedLLM()), lambda q: True, Journal(tmp_path / "j.jsonl"), tools)
    assert agent.handle("pauze") == "Ok."
    assert seen == ["pauze"] and ran == []  # the model was asked; the CONFIRM tool never ran as a reflex
    events = [json.loads(line)["event"] for line in (tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "reflex" not in events

FRONT = "Notepad"
# Every fixed phrase of the table, mapped by hand next to iris/reflex.py; a scroll takes the window in front.
PHRASES: tuple[tuple[str, str, dict[str, str]], ...] = (  # the empty clock arguments need the annotation for mypy
    ("pauze", "media_key", {"key": "play_pause"}),
    ("pauzeer", "media_key", {"key": "play_pause"}),
    ("pause", "media_key", {"key": "play_pause"}),
    ("play", "media_key", {"key": "play_pause"}),
    ("speel af", "media_key", {"key": "play_pause"}),
    ("afspelen", "media_key", {"key": "play_pause"}),
    ("wiedergabe", "media_key", {"key": "play_pause"}),
    ("lecture", "media_key", {"key": "play_pause"}),
    ("reproducir", "media_key", {"key": "play_pause"}),
    ("volgende", "media_key", {"key": "next"}),
    ("volgend nummer", "media_key", {"key": "next"}),
    ("next", "media_key", {"key": "next"}),
    ("next song", "media_key", {"key": "next"}),
    ("skip", "media_key", {"key": "next"}),
    ("nächster", "media_key", {"key": "next"}),
    ("nächstes lied", "media_key", {"key": "next"}),
    ("suivant", "media_key", {"key": "next"}),
    ("siguiente", "media_key", {"key": "next"}),
    ("vorige", "media_key", {"key": "previous"}),
    ("vorig nummer", "media_key", {"key": "previous"}),
    ("previous", "media_key", {"key": "previous"}),
    ("previous song", "media_key", {"key": "previous"}),
    ("vorheriger", "media_key", {"key": "previous"}),
    ("précédent", "media_key", {"key": "previous"}),
    ("anterior", "media_key", {"key": "previous"}),
    ("harder", "media_key", {"key": "volume_up"}),
    ("volume omhoog", "media_key", {"key": "volume_up"}),
    ("louder", "media_key", {"key": "volume_up"}),
    ("volume up", "media_key", {"key": "volume_up"}),
    ("lauter", "media_key", {"key": "volume_up"}),
    ("plus fort", "media_key", {"key": "volume_up"}),
    ("más alto", "media_key", {"key": "volume_up"}),
    ("sube el volumen", "media_key", {"key": "volume_up"}),
    ("zachter", "media_key", {"key": "volume_down"}),
    ("volume omlaag", "media_key", {"key": "volume_down"}),
    ("quieter", "media_key", {"key": "volume_down"}),
    ("volume down", "media_key", {"key": "volume_down"}),
    ("leiser", "media_key", {"key": "volume_down"}),
    ("moins fort", "media_key", {"key": "volume_down"}),
    ("más bajo", "media_key", {"key": "volume_down"}),
    ("baja el volumen", "media_key", {"key": "volume_down"}),
    ("dempen", "media_key", {"key": "mute"}),
    ("geluid uit", "media_key", {"key": "mute"}),
    ("mute", "media_key", {"key": "mute"}),
    ("stumm", "media_key", {"key": "mute"}),
    ("couper le son", "media_key", {"key": "mute"}),
    ("silenciar", "media_key", {"key": "mute"}),
    ("scroll naar beneden", "scroll", {"direction": "down", "window": FRONT}),
    ("scroll omlaag", "scroll", {"direction": "down", "window": FRONT}),
    ("naar beneden", "scroll", {"direction": "down", "window": FRONT}),
    ("scroll down", "scroll", {"direction": "down", "window": FRONT}),
    ("runterscrollen", "scroll", {"direction": "down", "window": FRONT}),
    ("nach unten scrollen", "scroll", {"direction": "down", "window": FRONT}),
    ("défile vers le bas", "scroll", {"direction": "down", "window": FRONT}),
    ("desplázate hacia abajo", "scroll", {"direction": "down", "window": FRONT}),
    ("scroll naar boven", "scroll", {"direction": "up", "window": FRONT}),
    ("scroll omhoog", "scroll", {"direction": "up", "window": FRONT}),
    ("naar boven", "scroll", {"direction": "up", "window": FRONT}),
    ("scroll up", "scroll", {"direction": "up", "window": FRONT}),
    ("hochscrollen", "scroll", {"direction": "up", "window": FRONT}),
    ("nach oben scrollen", "scroll", {"direction": "up", "window": FRONT}),
    ("défile vers le haut", "scroll", {"direction": "up", "window": FRONT}),
    ("desplázate hacia arriba", "scroll", {"direction": "up", "window": FRONT}),
    ("hoe laat is het", "clock", {}),
    ("wat is de tijd", "clock", {}),
    ("what time is it", "clock", {}),
    ("what's the time", "clock", {}),
    ("wie spät ist es", "clock", {}),
    ("quelle heure est-il", "clock", {}),
    ("qué hora es", "clock", {}),
)


@pytest.mark.parametrize("phrase,name,args", PHRASES)
def test_every_fixed_phrase_maps_to_its_tool_and_arguments(phrase, name, args):
    assert match(phrase, lambda: FRONT) == (name, args)


def test_every_tool_a_reflex_can_run_is_safe():
    """A reflex runs straight to its tool without asking, so every tool in the table must be a safe one."""
    for name in {_name for _phrase, _name, _args in PHRASES}:
        assert TOOLS[name].tier == SAFE


def test_foreground_title_returns_the_window_that_is_in_front(monkeypatch):
    """The ctypes path itself with a fake windll; no real window is touched and it runs on any OS."""

    class Fn:
        """Callable stand-in that also accepts the restype and argtypes assignments the code makes."""

        def __init__(self, fn: Callable[..., Any]) -> None:
            self._fn = fn

        def __call__(self, *args: Any) -> Any:
            return self._fn(*args)

    def read_text(hwnd: int, buf: Any, size: int) -> int:
        assert size == 12  # the buffer is one character wider than the reported length
        buf.value = "Fake window"
        return len("Fake window")

    user32 = SimpleNamespace(GetForegroundWindow=Fn(lambda: 42), GetWindowTextLengthW=Fn(lambda hwnd: 11),
                             GetWindowTextW=Fn(read_text))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    assert foreground_title() == "Fake window"

    # no window in front at all (locked screen), or one without a title: nothing to scroll and nothing to name
    monkeypatch.setattr(user32, "GetForegroundWindow", Fn(lambda: 0))
    assert foreground_title() == ""
    monkeypatch.setattr(user32, "GetForegroundWindow", Fn(lambda: 42))
    monkeypatch.setattr(user32, "GetWindowTextLengthW", Fn(lambda hwnd: 0))
    assert foreground_title() == ""


def test_pauze_runs_the_media_key_once_and_never_calls_the_model(tmp_path):
    """A media key answers with silence: the user just watched it happen, so no words are spoken."""
    ran = []

    def media_key(key: str) -> str:
        ran.append(key)
        return "ok"

    agent = Agent(cast(LMStudio, NoModel()), lambda q: True, Journal(tmp_path / "j.jsonl"),
                  {"media_key": tool("media_key", media_key)})
    assert agent.handle("pauze") == ""  # the answer of a media key is silence
    assert ran == ["play_pause"]
    lines = (tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line)["event"] for line in lines]
    assert events[:6] == ["request", "reflex", "tool", "tool_timing", "answer", "timing"]
    timing = json.loads(lines[-1])  # the request spent no model time: that is what a reflex is for
    assert timing["llm_calls"] == 0 and timing["tool_calls"] == 1


def test_a_reflex_whose_tool_returns_an_error_goes_on_to_the_model(tmp_path):
    """A tool that answers in its own error words leaves the request to the model, which can make sense of them."""

    def broken() -> str:
        return "error: the clock could not be read"

    seen = []

    class ScriptedLLM:
        def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
            seen.append(messages)
            return Reply("It is tea o'clock.", [], {"role": "assistant", "content": "It is tea o'clock."})

    agent = Agent(cast(LMStudio, ScriptedLLM()), lambda q: True, Journal(tmp_path / "j.jsonl"),
                  {"clock": tool("clock", broken)})
    assert agent.handle("what time is it") == "It is tea o'clock."
    assert len(seen) == 1  # exactly one model call: the failed reflex fell through to the loop
