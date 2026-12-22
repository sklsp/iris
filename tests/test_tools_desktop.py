"""The top-level window list from EnumWindows. The fakes act like user32 and dwmapi: EnumWindows calls the callback
once per window in z-order, a title is read through GetWindowTextLengthW/GetWindowTextW into a buffer, and
DwmGetWindowAttribute(DWMWA_CLOAKED) writes a flag through its pointer and returns 0 (or an error code without DWM)."""

import ctypes
from typing import Any

from iris import tools


class User32:
    """Windows as (hwnd, title, visible); titles can change between reads, like Notepad's '*' after typing."""

    def __init__(self, windows: list[tuple[int, str, bool]]) -> None:
        self.windows = windows

    def EnumWindows(self, callback: Any, lparam: int) -> int:
        for hwnd, _, _ in self.windows:
            if not callback(hwnd, lparam):
                break
        return 1

    tooltips: frozenset[int] = frozenset()

    def GetClassNameW(self, hwnd: int, buf: Any, size: int) -> int:
        buf.value = "tooltips_class32" if hwnd in self.tooltips else "Notepad"
        return len(buf.value)

    def IsWindowVisible(self, hwnd: int) -> int:
        return int(next(v for h, _, v in self.windows if h == hwnd))

    def GetWindowTextLengthW(self, hwnd: int) -> int:
        return len(next(t for h, t, _ in self.windows if h == hwnd))

    def GetWindowTextW(self, hwnd: int, buf: Any, size: int) -> int:
        text = next(t for h, t, _ in self.windows if h == hwnd)[: size - 1]
        buf.value = text
        return len(text)


class Dwm:
    """DWMWA_CLOAKED (attribute 14) per window; `fails` answers like a machine without the desktop window manager."""

    def __init__(self, cloaked: set[int], fails: bool = False) -> None:
        self.cloaked, self.fails = cloaked, fails
        self.asked: list[int] = []

    def DwmGetWindowAttribute(self, hwnd: Any, attribute: int, pointer: Any, size: int) -> int:
        self.asked.append(attribute)
        if self.fails:
            return -2147024809  # E_INVALIDARG, as a failed HRESULT
        ctypes.cast(pointer, ctypes.POINTER(ctypes.c_int)).contents.value = 1 if hwnd.value in self.cloaked else 0
        return 0


def test_top_level_keeps_visible_windows_that_are_not_cloaked_in_z_order():
    user32 = User32([(30, "Notepad", True), (10, "Hidden", False), (20, "Calculator", True), (40, "", True)])
    dwm = Dwm(cloaked={20})  # a suspended Store app: visible, but cloaked
    assert tools._top_level(user32, dwm) == [30, 40]
    assert set(dwm.asked) == {14}  # DWMWA_CLOAKED, only asked for visible windows
    assert len(dwm.asked) == 3


def test_top_level_shows_every_visible_window_when_dwm_can_not_say():
    user32 = User32([(1, "A", True), (2, "B", True)])
    assert tools._top_level(user32, Dwm(cloaked={1, 2}, fails=True)) == [1, 2]


def test_a_top_window_reads_its_title_live_and_wraps_uia_only_when_needed():
    user32 = User32([(7, "Naamloos - Kladblok", True)])
    wrapped: list[int] = []

    class Wrapper:
        def descendants(self) -> list[str]:
            return ["Edit"]

    def wrap(hwnd: int) -> Wrapper:
        wrapped.append(hwnd)
        return Wrapper()

    w = tools._TopWindow(7, user32, wrap)
    assert w.window_text() == "Naamloos - Kladblok" and wrapped == []  # finding a window by title costs no UIA call
    user32.windows[0] = (7, "*Naamloos - Kladblok", True)
    assert w.window_text() == "*Naamloos - Kladblok"  # read live, not remembered
    assert w.descendants() == ["Edit"] and w.descendants() == ["Edit"]
    assert wrapped == [7] and w.handle == 7  # one wrapper, made on first use and kept


def test_the_desktop_lists_one_top_window_per_handle(monkeypatch):
    monkeypatch.setattr(tools, "_top_level", lambda: [5, 9])
    windows = tools._Desktop().windows()
    assert [w.handle for w in windows] == [5, 9]
    assert all(isinstance(w, tools._TopWindow) for w in windows)
    assert isinstance(tools._desktop(), tools._Desktop)


def test_the_uia_wrapper_is_pywinautos_generic_one(monkeypatch):
    import pywinauto.controls.uiawrapper as uiawrapper
    import pywinauto.uia_element_info as info

    monkeypatch.setattr(info, "UIAElementInfo", lambda hwnd: ("info", hwnd))
    monkeypatch.setattr(uiawrapper, "UIAWrapper", lambda element: ("wrapper", element))
    assert tools._uia_wrapper(42) == ("wrapper", ("info", 42))


def test_a_tooltip_is_no_window():
    user32 = User32([(1, "Save (Ctrl+S)", True), (2, "Notepad", True)])
    user32.tooltips = frozenset({1})
    assert tools._top_level(user32, Dwm(cloaked=set())) == [2]
