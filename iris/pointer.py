"""A click-through marker that shows where to click. It runs as its own process, started with
`python -m iris.pointer left top width height seconds label`.

The window is a borderless, topmost layered window with WS_EX_TRANSPARENT set: every click passes straight through it
and the keyboard stays wherever it was. It draws one rectangle MARGIN pixels around the given screen rectangle
and a small dark label box below it (above when there is no room), then closes itself after the given seconds.
Iris starts it from tools.point_at, which the operator registers by hand; nothing here runs on its own.
Stdlib only: tkinter and ctypes."""

from __future__ import annotations

import contextlib
import sys
from typing import Any

from iris.overlay import Win32  # the window-style constants; see click_through() below

TITLE = "Iris pointer"  # the marker's own window: list_windows skips it, and guide must not take it for the user's step
MARGIN = 8     # px between the control's rectangle and the drawn frame
BORDER = 4     # thickness of the drawn frame, in px
LABEL_GAP = 6  # px between the frame and the label box
LABEL_H = 26   # height of the label box, in px
COLOUR = "#ff4f5e"                      # the frame: loud enough to notice on any background
KEY = "#010203"                         # see-through colour, same as iris.overlay's; everything else is transparent
LABEL_BG, LABEL_FG = "#1b1b1b", "#ffffff"  # dark label box so its text reads over anything


def layout(left: int, top: int, width: int, height: int, screen_w: int,
           screen_h: int) -> dict[str, tuple[int, int, int, int]]:
    """The (x, y, w, h) of the frame and the label box for a control rectangle on a screen.

    The frame sits MARGIN outside the control on every side, clamped to the screen; the label box spans the
    frame's width directly below it, or above when there is no room below. Pure: tests pin literal values."""
    fx = max(0, left - MARGIN)
    fy = max(0, top - MARGIN)
    fw = min(screen_w, left + width + MARGIN) - fx
    fh = min(screen_h, top + height + MARGIN) - fy
    below = fy + fh + LABEL_GAP
    ly = below if below + LABEL_H <= screen_h else max(0, fy - LABEL_GAP - LABEL_H)
    return {"frame": (fx, fy, fw, fh), "label": (fx, ly, min(fw, screen_w - fx), LABEL_H)}


def corners(x: int, y: int, w: int, h: int) -> list[int]:
    """The frame path back to its first corner, inset half a border so the BORDER-wide stroke sits inside the box."""
    b = BORDER // 2
    return [x + b, y + b, x + w - b, y + b, x + w - b, y + h - b, x + b, y + h - b, x + b, y + b]


def draw(canvas: Any, frame: tuple[int, int, int, int], box: tuple[int, int, int, int], text: str) -> None:
    """One rectangle for the frame and one label on a canvas in window coordinates. Tk's canvas rectangles have no
    line width, so the frame is a closed polyline of BORDER thickness."""
    canvas.create_line(*corners(*frame), width=BORDER, fill=COLOUR)
    lx, ly, lw, lh = box
    canvas.create_rectangle(lx, ly, lx + lw, ly + lh, fill=LABEL_BG, outline="")
    if text.strip():
        canvas.create_text(lx + lw // 2, ly + lh // 2, text=text, fill=LABEL_FG)


def click_through(user32: Any, hwnd: int) -> None:
    """Give the window the styles that let every click pass through it and keep it out of taskbar and focus.

    The idea is Win32.no_focus in iris.overlay with WS_EX_TRANSPARENT kept on: there the cancel button needs its
    clicks; here no click may ever land on this window."""
    style = user32.GetWindowLongW(hwnd, Win32.GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, Win32.GWL_EXSTYLE, style | Win32.WS_EX_TRANSPARENT | Win32.WS_EX_LAYERED
                          | Win32.WS_EX_TOOLWINDOW | Win32.WS_EX_NOACTIVATE)


def run(tk: Any, user32: Any, left: int, top: int, width: int, height: int, seconds: float, label: str = "") -> None:
    """Show the marker over a screen rectangle and close it after `seconds`; returns once the window is gone."""
    if user32 is not None:
        with contextlib.suppress(Exception):  # blurry coordinates are better than no marker at all
            user32.SetProcessDPIAware()
    root = tk.Tk()
    root.title(TITLE)  # Tk would call it "tk"; a known title keeps it out of Iris's own window list
    root.withdraw()  # Tk makes the real top-level window only when it is first mapped; build it out of sight
    root.overrideredirect(True)  # borderless: frame and label only, no title bar to click on
    root.configure(bg=KEY)
    root.attributes("-topmost", True)
    with contextlib.suppress(tk.TclError):
        root.attributes("-transparentcolor", KEY)  # Windows only: everything but frame and label is see-through
    # lay out on the virtual screen (every monitor), not the primary one: a monitor left of or above the primary has
    # negative coordinates, and clamping to the primary's 0..width would pin the frame to the wrong screen
    vx, vy, vw, vh = 0, 0, int(root.winfo_screenwidth()), int(root.winfo_screenheight())
    if user32 is not None:
        m = user32.GetSystemMetrics
        vx, vy, vw, vh = int(m(76)), int(m(77)), int(m(78)), int(m(79))  # SM_X/Y/CX/CYVIRTUALSCREEN
    boxes = layout(left - vx, top - vy, width, height, vw, vh)
    (fx, fy, fw, fh), (lx, ly, lw, lh) = boxes["frame"], boxes["label"]
    fx, fy, lx, ly = fx + vx, fy + vy, lx + vx, ly + vy
    x0, y0 = min(fx, lx), min(fy, ly)  # one window covers the frame and its label box together
    w, h = max(fx + fw, lx + lw) - x0, max(fy + fh, ly + lh) - y0
    root.geometry(f"{w}x{h}+{x0}+{y0}")
    canvas = tk.Canvas(root, width=w, height=h, bg=KEY, highlightthickness=0, bd=0)
    canvas.pack()
    draw(canvas, (fx - x0, fy - y0, fw, fh), (lx - x0, ly - y0, lw, lh), label)
    if user32 is not None:
        root.deiconify()  # map it once so Windows gives the window its handle...
        root.update()
        click_through(user32, int(root.wm_frame(), 16))
    root.after(int(seconds * 1000), root.destroy)
    root.mainloop()


def main(argv: list[str], tk: Any, user32: Any) -> int:
    """`python -m iris.pointer left top width height seconds label`: draw the marker and wait until it closes."""
    if len(argv) < 6:
        print("usage: python -m iris.pointer left top width height seconds label", file=sys.stderr)
        return 2
    try:
        left, top, width, height = (int(s) for s in argv[1:5])
        seconds = float(argv[5])
    except ValueError:
        print(f"iris.pointer: bad numbers in {argv[1:6]}", file=sys.stderr)
        return 2
    run(tk, user32, left, top, width, height, max(0.0, seconds), " ".join(argv[6:]))
    return 0


if __name__ == "__main__":
    import ctypes
    import tkinter as tk
    sys.exit(main(sys.argv, tk, ctypes.windll.user32 if hasattr(ctypes, "windll") else None))
