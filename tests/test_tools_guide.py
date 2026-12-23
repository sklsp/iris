"""guide: mark one control at a time and wait until the user did that step. The fakes behave like a real app: the
window's controls change when the user acts (simulated inside the fake sleep, which is where real time would pass),
markers are processes that can be ended by their own handle, and nothing in guide may click or type."""

import subprocess
import sys
from typing import Any

import pytest

from iris import tools


class Rect:
    def __init__(self, left: int, top: int, width: int, height: int) -> None:
        self.left, self.top, self._w, self._h = left, top, width, height

    def width(self) -> int:
        return self._w

    def height(self) -> int:
        return self._h


class Control:
    def __init__(self, name: str, kind: str = "Button", rect: Rect | None = None) -> None:
        self.name, self.kind, self.rect = name, kind, rect or Rect(10, 20, 30, 40)

    @property
    def element_info(self) -> Any:
        return type("Info", (), {"control_type": self.kind})()

    def window_text(self) -> str:
        return self.name

    def rectangle(self) -> Rect:
        return self.rect

    def invoke(self, *a: Any, **k: Any) -> None:
        raise AssertionError("guide must never click")

    click_input = invoke
    type_keys = invoke


class Window:
    def __init__(self, title: str, controls: list[Control]) -> None:
        self.title, self.controls, self.handle = title, controls, id(self)

    def window_text(self) -> str:
        return self.title

    def descendants(self) -> list[Control]:
        return list(self.controls)


class Marker:
    """A started iris.pointer process: guide ends it by this handle when the step is done or times out."""

    def __init__(self, argv: list[str], windows: list[Any]) -> None:
        self.argv, self.ended, self.windows = argv, False, windows
        self.window = Window("Iris pointer", [])  # the real marker is a top-level window with this title
        windows.append(self.window)

    def terminate(self) -> None:
        self.ended = True
        self.windows.remove(self.window)  # its process ends, so its window goes


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"windows": [], "markers": [], "t": 0.0, "user": []}
    # the desktop, not _windows: the real _windows must filter Iris's own marker windows out
    monkeypatch.setattr(tools, "_desktop", lambda: type("Desk", (), {"windows": lambda self: list(state["windows"])})())

    def popen(argv: list[str], **kw: Any) -> Marker:
        assert kw == {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        m = Marker(argv, state["windows"])
        state["markers"].append(m)
        return m

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(tools, "cancelled", lambda: False)  # an earlier test's agent may have left its flag here
    return state


def run(desk: dict[str, Any], window: str, steps: Any, seconds: float = 30) -> str:
    """guide with a clock that sleep advances; each user action is (at seconds, function) and happens in that sleep."""

    def sleep(s: float) -> None:
        desk["t"] += s
        while desk["user"] and desk["user"][0][0] <= desk["t"]:
            desk["user"].pop(0)[1]()

    return tools.guide(window, steps, seconds, sleep=sleep, clock=lambda: desk["t"])


def test_two_steps_the_user_takes_each_marked_in_turn(desk):
    file_menu, save_as = Control("Bestand", "MenuItem", Rect(5, 30, 60, 20)), Control("Opslaan als", "MenuItem")
    pad = Window("Naamloos - Kladblok", [file_menu])
    desk["windows"] = [pad]
    dialog = Window("Opslaan als", [Control("Bestandsnaam", "Edit")])
    desk["user"] = [(1.0, lambda: pad.controls.append(save_as)),        # the user opens the File menu
                    (3.0, lambda: desk["windows"].append(dialog))]       # and clicks Save as: a dialog opens
    out = run(desk, "Kladblok", [{"control": "Bestand", "label": "1. open Bestand"},
                                 {"control": "Opslaan als", "label": "2. kies Opslaan als"}])
    assert out == "step 1 'Bestand': done\nstep 2 'Opslaan als': done"
    first, second = desk["markers"]
    assert first.argv == [sys.executable, "-m", "iris.pointer", "5", "30", "60", "20", "30", "1. open Bestand"]
    assert second.argv[-1] == "2. kies Opslaan als"
    assert first.ended and second.ended  # each marker is ended by its own handle once its step is done


def test_a_step_not_taken_in_time_stops_the_guide_there(desk):
    desk["windows"] = [Window("Word", [Control("Bold"), Control("Italic")])]
    out = run(desk, "Word", [{"control": "Bold"}, {"control": "Italic"}], seconds=5)
    assert out == "step 1 'Bold': not done within 5 s; stopped"
    assert len(desk["markers"]) == 1 and desk["markers"][0].ended  # the second step is never shown
    assert desk["markers"][0].argv[-2:] == ["5", "1/2"]  # no label: the step number


def test_a_missing_next_control_says_how_far_it_got(desk):
    win = Window("Word", [Control("Bold")])
    desk["windows"] = [win]
    desk["user"] = [(0.5, lambda: win.controls.append(Control("Something else")))]
    out = run(desk, "Word", [{"control": "Bold"}, {"control": "Ghost"}])
    assert out == ("step 1 'Bold': done\n"
                   "step 2: no control named 'Ghost' in 'Word'; read_window lists its controls")


def test_a_window_that_closes_counts_as_the_step_done(desk):
    dialog = Window("Afdrukken", [Control("Annuleren")])
    desk["windows"] = [dialog]
    desk["user"] = [(0.25, lambda: desk["windows"].remove(dialog))]
    assert run(desk, "Afdrukken", [{"control": "Annuleren"}]) == "step 1 'Annuleren': done"


@pytest.mark.parametrize("steps", [[], [{"control": "a"}] * 9, "Bestand", [{"label": "x"}], [{"control": "  "}]])
def test_bad_steps_are_refused_before_anything_is_shown(desk, steps):
    desk["windows"] = [Window("Word", [Control("a")])]
    assert run(desk, "Word", steps).startswith("error:")
    assert desk["markers"] == []


def test_seconds_are_clamped_between_5_and_120(desk):
    desk["windows"] = [Window("Word", [Control("Bold")])]
    run(desk, "Word", [{"control": "Bold"}], seconds=1)
    run(desk, "Word", [{"control": "Bold"}], seconds=999)
    assert [m.argv[-2] for m in desk["markers"]] == ["5", "120"]


def test_a_control_whose_full_name_hides_a_never_word_is_never_marked(desk):
    desk["windows"] = [Window("Mail", [Control("Send now")])]
    out = run(desk, "Mail", [{"control": "now"}])
    assert out == "step 1: 'now' matches the control 'Send now'; use its full name"
    assert desk["markers"] == []  # the tier would have judged "now", so nothing is shown for "Send now"


def test_what_is_not_the_users_step_does_not_count_as_one(desk):
    word, other = Window("Word", [Control("Bold")]), Window("Song A", [])
    desk["windows"] = [word, other]

    def hover() -> None:
        word.controls.append(Control("Bold (Ctrl+B)", "ToolTip"))

    def next_song() -> None:
        other.title = "Song B"

    desk["user"] = [(0.5, desk["windows"].reverse), (1.0, next_song), (1.5, hover)]
    assert run(desk, "Word", [{"control": "Bold"}], seconds=5) == "step 1 'Bold': not done within 5 s; stopped"
    assert desk["user"] == []  # all three happened, and none was taken for the click


def test_the_cancel_button_ends_the_wait_and_the_marker(desk, monkeypatch):
    desk["windows"] = [Window("Word", [Control("Bold"), Control("Italic")])]
    monkeypatch.setattr(tools, "cancelled", lambda: desk["t"] >= 1)
    out = run(desk, "Word", [{"control": "Bold"}, {"control": "Italic"}], seconds=120)
    assert out == "step 1 'Bold': cancelled by the user"
    assert desk["t"] == 1 and [m.ended for m in desk["markers"]] == [True]


def test_a_window_gone_before_the_next_step_keeps_the_progress(desk):
    dialog = Window("Afdrukken", [Control("OK")])
    desk["windows"] = [dialog]
    desk["user"] = [(0.25, lambda: desk["windows"].remove(dialog))]
    out = run(desk, "Afdrukken", [{"control": "OK"}, {"control": "Sluiten"}])
    assert out.startswith("step 1 'OK': done\nstep 2: no window whose title contains 'Afdrukken'")


def test_a_read_that_fails_while_the_screen_changes_is_asked_again(desk):
    menu = Window("Word", [Control("Bold")])
    desk["windows"] = [menu]
    real = menu.descendants

    def broken() -> list[Control]:
        raise OSError("an event was unable to invoke any of the subscribers")  # a UIA call on a closing menu

    def closing() -> None:
        menu.descendants = broken  # type: ignore[method-assign]

    def settled() -> None:
        menu.descendants = real  # type: ignore[method-assign]
        menu.controls.append(Control("Italic"))

    desk["user"] = [(0.25, closing), (1.0, settled)]
    assert run(desk, "Word", [{"control": "Bold"}]) == "step 1 'Bold': done"
    assert desk["t"] == 1.0
