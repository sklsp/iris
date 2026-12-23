"""K5 takeover detection: the Watch on its own, the real ctypes sources against a fake windll, and the agent
stopping screen calls once the user has taken over."""

import json
from types import SimpleNamespace
from typing import cast

from iris.agent import Agent, Journal
from iris.llm import LMStudio, Reply, ToolCall
from iris.takeover import MOVE_LIMIT_PX, SCREEN_TOOLS, USER_TOOLS, Watch, cursor_pos, last_input_tick
from iris.tools import SAFE, TOOLS, Tool


class ScriptedLLM:
    """Plays back replies in order and records what the model was shown."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def chat(self, messages, tools):
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0)


def test_the_user_tool_set_matches_the_registry():
    """Every name in USER_TOOLS is a real tool, so a renamed or removed one cannot silently lose its disarm."""
    for name in USER_TOOLS:
        assert name in TOOLS


class RecordingWatch(Watch):
    """A real Watch over a fake cursor and input tick that also counts arm, disarm and taken calls.

    grab is where the user's hand moves to right after a tool call arms the watch: arming happens once the tool has
    returned (so the snapshot holds where Iris left the cursor), which is exactly when a real takeover would start."""

    def __init__(self, grab=None):
        super().__init__(lambda: self.pos, lambda: self.tick)
        self.pos = (100, 200)  # where the cursor is; tests move it between two screen tools
        self.tick = 7  # ms of the newest input event; tests bump it when the user typed or moved
        self.grab = grab  # None keeps the hand still; a position makes every arm() end with the user holding it there
        self.armed = self.disarmed = self.checked = 0

    def arm(self):
        self.armed += 1
        super().arm()
        if self.grab is not None:
            self.pos = self.grab

    def disarm(self):
        self.disarmed += 1
        super().disarm()

    def taken(self):
        self.checked += 1
        return super().taken()


def batch(*calls):
    """One assistant reply holding one tool call per (call id, name, args) triple."""
    tcs = [ToolCall(cid, name, args) for cid, name, args in calls]
    return Reply("", tcs, {"role": "assistant", "content": "", "tool_calls": [
        {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.args)}}
        for c in tcs]})


def answer(text):
    return Reply(text, [], {"role": "assistant", "content": text})


def journal(tmp_path):
    return [json.loads(line) for line in (tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()]


# --- Watch on its own -------------------------------------------------------------------------


def fake_cursor(box: dict[str, list[int]]):
    """A cursor callable over the mutable box; indexes give exactly two ints so mypy sees tuple[int, int]."""
    return lambda: (box["pos"][0], box["pos"][1])


def test_a_watch_that_is_not_armed_is_never_taken():
    w = Watch(lambda: (500, 600), lambda: 99)
    assert not w.taken()  # nothing was armed after a screen tool: no opinion about takeover


def test_five_px_stays_and_seven_px_is_a_takeover_on_either_axis():
    box = {"pos": [100, 200], "tick": [7]}
    w = Watch(fake_cursor(box), lambda: box["tick"][0])
    w.arm()
    assert MOVE_LIMIT_PX == 6  # the literal threshold the next lines check both sides of
    box["pos"] = [105, 200]  # 5 px on x: a resting hand near the spot is not a takeover
    assert not w.taken()
    box["pos"] = [107, 200]  # 7 px on x: more than six on one axis is enough
    assert w.taken()
    box["pos"] = [100, 206]  # 6 px on y alone: still not a takeover
    assert not w.taken()
    box["pos"] = [100, 207]  # 7 px on y alone: taken
    assert w.taken()


def test_a_new_input_tick_is_taken_even_when_the_cursor_still():
    box = {"pos": [100, 200], "tick": [7]}
    w = Watch(fake_cursor(box), lambda: box["tick"][0])
    w.arm()
    assert not w.taken()
    box["tick"] = [8]  # the user typed or moved without moving far: a newer tick is enough
    assert w.taken()


def test_disarm_clears_a_takeover():
    box = {"pos": [100, 200], "tick": [7]}
    w = Watch(fake_cursor(box), lambda: box["tick"][0])
    w.arm()
    box["pos"] = [400, 500]
    assert w.taken()
    w.disarm()
    assert not w.taken()  # a new request starts fresh even though the cursor is far from where it was armed


# --- the real sources against a fake windll ------------------------------------------------------

def test_cursor_pos_and_last_input_tick_use_the_real_ctypes_calls(monkeypatch):
    def get_cursor_pos(ptr):
        ptr.contents.x = 300  # a pointer object, so the fake fills it exactly like GetCursorPos does
        ptr.contents.y = 400
        return True

    def get_last_input_info(ptr):
        assert ptr.contents.cbSize == 8  # sizeof(_LASTINPUTINFO) on Windows: two c_uint fields
        ptr.contents.dwTime = 1234
        return True

    monkeypatch.setattr("ctypes.windll", SimpleNamespace(user32=SimpleNamespace(
        GetCursorPos=get_cursor_pos, GetLastInputInfo=get_last_input_info)), raising=False)
    assert cursor_pos() == (300, 400)
    assert last_input_tick() == 1234


# --- the agent stops screen calls once taken ------------------------------------------------------

def two_clicks():
    return batch(("c1", "click", {"control": "Save"}), ("c2", "click", {"control": "Close"}))


def journal_events(tmp_path):
    return [e["event"] for e in journal(tmp_path)]


def test_the_second_click_is_stopped_when_the_user_takes_over(tmp_path):
    ran: list[dict[str, object]] = []

    def rec(**kw):
        ran.append(kw)
        return "clicked"

    # the user grabs the mouse right after the first click's tool call returns and arms the watch
    agent = Agent(cast(LMStudio, ScriptedLLM(two_clicks(), answer("done"))), lambda q: True,
                  Journal(tmp_path / "j.jsonl"),
                  {"click": Tool("click", "", {}, [], SAFE, rec)}, watch=RecordingWatch(grab=(400, 500)))

    assert agent.handle("save it") == ""  # the cancel answer is silence; the user sees and feels the stop
    assert ran == [{"control": "Save"}]  # the second click never runs
    events = journal_events(tmp_path)
    assert "takeover" in events  # logged once, when the check stopped the request
    assert events.count("cancelled") == 1
    assert agent.messages[-1]["content"] == "(cancelled by the user)"  # the turn closes like a cancel's does


def test_with_the_cursor_still_both_clicks_run(tmp_path):
    ran: list[dict[str, object]] = []

    def rec(**kw):
        ran.append(kw)
        return "clicked"

    agent = Agent(cast(LMStudio, ScriptedLLM(two_clicks(), answer("done"))), lambda q: True,
                  Journal(tmp_path / "j.jsonl"),
                  {"click": Tool("click", "", {}, [], SAFE, rec)}, watch=RecordingWatch())

    assert agent.handle("save it") == "done"  # nothing moved: the request finishes normally
    assert ran == [{"control": "Save"}, {"control": "Close"}]
    events = journal_events(tmp_path)
    assert "takeover" not in events and "cancelled" not in events


def test_a_non_screen_tool_between_two_clicks_is_never_checked(tmp_path):
    ran: list[str] = []

    def click(**_kw):
        ran.append("click")
        return "click done"

    def status(**_kw):
        ran.append("status")
        return "status done"

    watch = RecordingWatch()
    agent = Agent(cast(LMStudio, ScriptedLLM(batch(("c1", "click", {"control": "Save"}), ("c2", "status", {})),
                                             answer("done"))),
                  lambda q: True, Journal(tmp_path / "j.jsonl"),
                  {"click": Tool("click", "", {}, [], SAFE, click),
                   "status": Tool("status", "", {}, [], SAFE, status)}, watch=watch)

    assert agent.handle("save it") == "done"
    assert ran == ["click", "status"]  # both run: the cursor never moved
    assert watch.checked == 1  # only the click checks; the status call is not a screen tool
    assert watch.armed == 1 and watch.disarmed == 1  # armed after the one screen tool, disarmed once at start


def test_a_guide_with_the_user_on_the_mouse_is_not_a_takeover(tmp_path):
    ran: list[str] = []
    watch = RecordingWatch()

    def click(**_kw):
        ran.append("click")
        return "clicked"

    def guide(**_kw):
        ran.append("guide")
        watch.pos = (900, 800)  # the user moves the mouse during guide: that is what guide asks them to do
        watch.tick += 1
        return "guided"

    agent = Agent(cast(LMStudio, ScriptedLLM(batch(("c1", "click", {"control": "Save"}), ("g1", "guide", {}),
                                                   ("c2", "click", {"control": "Close"})), answer("done"))),
                  lambda q: True, Journal(tmp_path / "j.jsonl"),
                  {"click": Tool("click", "", {}, [], SAFE, click),
                   "guide": Tool("guide", "", {}, [], SAFE, guide)}, watch=watch)

    assert agent.handle("show me") == "done"  # the request finishes normally; nothing was cancelled
    assert ran == ["click", "guide", "click"]  # both clicks run around the guide
    events = journal_events(tmp_path)
    assert "takeover" not in events and "cancelled" not in events  # the user's own mouse use is journaled as nothing


def test_a_moved_mouse_around_a_non_user_tool_is_still_a_takeover(tmp_path):
    ran: list[str] = []
    watch = RecordingWatch()

    def click(**_kw):
        ran.append("click")
        return "clicked"

    def status(**_kw):
        ran.append("status")
        watch.pos = (900, 800)  # not a user tool: the movement counts against the earlier screen tool's arm()
        watch.tick += 1
        return "status done"

    agent = Agent(cast(LMStudio, ScriptedLLM(batch(("c1", "click", {"control": "Save"}), ("s1", "status", {}),
                                                   ("c2", "click", {"control": "Close"})))),
                  lambda q: True, Journal(tmp_path / "j.jsonl"),
                  {"click": Tool("click", "", {}, [], SAFE, click),
                   "status": Tool("status", "", {}, [], SAFE, status)}, watch=watch)

    assert agent.handle("save it") == ""  # the cancel answer is silence; the second click never runs
    assert ran == ["click", "status"]
    events = journal_events(tmp_path)
    assert "takeover" in events and events.count("cancelled") == 1


def test_without_a_watch_two_clicks_run(tmp_path):
    ran: list[str] = []

    def rec(**kw):
        ran.append(kw["control"])
        return "clicked"

    agent = Agent(cast(LMStudio, ScriptedLLM(two_clicks(), answer("done"))), lambda q: True,
                  Journal(tmp_path / "j.jsonl"),
                  {"click": Tool("click", "", {}, [], SAFE, rec)})  # watch=None is the old behaviour

    assert agent.handle("save it") == "done"
    assert ran == ["Save", "Close"]


def test_a_reflex_screen_call_arms_the_watch_too(tmp_path):
    ran: list[str] = []

    def scroll(direction, window):  # both names come from how the agent passes the tool's arguments
        ran.append(direction)
        return "scrolled"

    watch = RecordingWatch()
    agent = Agent(cast(LMStudio, ScriptedLLM(answer("done"))), lambda q: True, Journal(tmp_path / "j.jsonl"),
                  {"scroll": Tool("scroll", "", {}, [], SAFE, scroll)},
                  foreground=lambda: "Notepad", watch=watch)

    assert agent.handle("scroll down") == ""  # the fixed phrase runs straight to its tool; scroll says nothing
    assert ran == ["down"] and watch.armed == 1 and watch.disarmed == 1


def test_the_screen_tool_set_matches_the_registry():
    """Every name in SCREEN_TOOLS is a real tool, so a renamed or removed tool can not hide from the check."""
    for name in SCREEN_TOOLS:
        assert name in TOOLS
