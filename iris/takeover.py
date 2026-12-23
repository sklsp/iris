"""Takeover detection: notice when the user grabs the mouse or keyboard back after Iris drove the screen.

The agent arms a Watch right after every tool call that touches the screen. Before the next such call it asks
taken(): if the cursor moved more than MOVE_LIMIT_PX on either axis, or an input tick newer than at arm time showed
up, the user is driving now and running another click would fight their hand. The pixel slack absorbs Windows mouse
acceleration and a resting hand; the fresh tick catches typing without movement."""

import ctypes
from collections.abc import Callable
from ctypes import Structure, c_int32, c_uint, sizeof
from typing import ClassVar


class _POINT(Structure):
    """What GetCursorPos fills in: the cursor position in physical screen pixels."""

    _fields_: ClassVar[list[tuple[str, type]]] = [("x", c_int32), ("y", c_int32)]


class _LASTINPUTINFO(Structure):
    """What GetLastInputInfo fills in: the struct size and ms since the last keyboard or mouse event."""

    _fields_: ClassVar[list[tuple[str, type]]] = [("cbSize", c_uint), ("dwTime", c_uint)]


MOVE_LIMIT_PX = 6  # a cursor further than this from where it was armed means the user moved it themselves


class Watch:
    """Armed between two of Iris's screen tools; taken() says whether the user took over since.

    Both sources are callables so tests can move them without a real mouse or keyboard."""

    def __init__(self, cursor: Callable[[], tuple[int, int]], last_input: Callable[[], int]):
        self._cursor = cursor  # the current position in physical pixels
        self._last_input = last_input  # ms of the newest input event; any key or mouse move changes it
        self._pos: tuple[int, int] | None = None  # where the cursor was when armed; both None while disarmed
        self._tick: int | None = None

    def arm(self) -> None:
        """Remember where the cursor is and which input tick it was on; called right after a screen tool ran."""
        self._pos = self._cursor()
        self._tick = self._last_input()

    def disarm(self) -> None:
        """Forget both, so only this request's own actions can arm the watch again."""
        self._pos = None
        self._tick = None

    def taken(self) -> bool:
        """True when armed and the cursor is more than MOVE_LIMIT_PX away on either axis or a newer input tick
        showed up since arm(). Always False while disarmed."""
        if self._pos is None or self._tick is None:
            return False
        x, y = self._cursor()
        ax, ay = self._pos
        if abs(x - ax) > MOVE_LIMIT_PX or abs(y - ay) > MOVE_LIMIT_PX:
            return True
        return self._last_input() != self._tick


SCREEN_TOOLS = frozenset({"click", "type_text", "press_keys", "scroll", "focus_window", "click_on_screen",
                          "close_window", "browser_click", "browser_type", "browser_scroll"})

# During guide, wait_for and point_at the user is supposed to use the mouse themselves, so their movement while one of
# these runs is expected, not a take-over: the agent disarms after such a tool ran, and only Iris's own later screen
# calls can arm and trip the watch again.
USER_TOOLS = frozenset({"guide", "wait_for", "point_at", "point_on_screen"})


def cursor_pos() -> tuple[int, int]:
    """The current mouse position in physical screen pixels (GetCursorPos), the unit the mouse moves in."""
    pt = _POINT()
    # a pointer object rather than byref: tests drive this through a fake windll that fills it like the DLL does
    ctypes.windll.user32.GetCursorPos(ctypes.pointer(pt))
    return pt.x, pt.y


def last_input_tick() -> int:
    """Milliseconds since the last keyboard or mouse event (GetLastInputInfo); any user input changes this."""
    info = _LASTINPUTINFO()
    info.cbSize = sizeof(info)  # Windows checks it; without it the call fails and dwTime stays zero
    ctypes.windll.user32.GetLastInputInfo(ctypes.pointer(info))
    return int(info.dwTime)  # c_uint reads as Any to mypy; the tick is a plain millisecond count
