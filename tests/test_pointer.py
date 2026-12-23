"""Tests for iris.pointer: the pure layout math and what main does with a fake Tk and a fake user32."""

from unittest import mock

from iris import pointer


# --- layout -----------------------------------------------------------------
def test_the_frame_sits_eight_pixels_outside_the_control():
    """A 100,100,200x50 control on a 1920x1080 screen: the frame starts at 92,92 and is 16 px wider and taller."""
    assert pointer.layout(100, 100, 200, 50, 1920, 1080) == {"frame": (92, 92, 216, 66),
                                                              "label": (92, 164, 216, 26)}


def test_the_label_goes_above_when_the_screen_ends_below():
    """Frame bottom at 1058 plus the gap and box would run past 1080; the label flips above the frame."""
    boxes = pointer.layout(100, 1000, 200, 50, 1920, 1080)
    assert boxes["frame"] == (92, 992, 216, 66)
    assert boxes["label"] == (92, 960, 216, 26)


def test_a_control_at_the_screen_edges_clamps_to_zero():
    """left-8 and top-8 are negative here; the frame starts at 0 but keeps its margin on the other two sides."""
    boxes = pointer.layout(2, 4, 50, 50, 1920, 1080)
    assert boxes["frame"] == (0, 0, 60, 62)
    assert boxes["label"] == (0, 68, 60, 26)


def test_a_control_that_runs_past_the_screen_edge_is_clamped_too():
    """1700+300+8 would end at 2008 on a 1920-wide screen; the frame stops at the edge."""
    boxes = pointer.layout(1700, 400, 300, 40, 1920, 1080)
    assert boxes["frame"] == (1692, 392, 228, 56)
    assert boxes["label"] == (1692, 454, 228, 26)


# --- drawing ------------------------------------------------------------------
def test_the_frame_path_is_closed_and_inset_half_a_border():
    assert pointer.corners(0, 0, 216, 66) == [2, 2, 214, 2, 214, 64, 2, 64, 2, 2]


def test_draw_puts_one_rectangle_and_one_label_on_the_canvas():
    canvas = mock.MagicMock()
    pointer.draw(canvas, (0, 0, 216, 66), (0, 72, 216, 26), "Search")
    frame_line = mock.call(2, 2, 214, 2, 214, 64, 2, 64, 2, 2, width=4, fill="#ff4f5e")
    assert canvas.create_line.call_args_list == [frame_line]
    label = mock.call(0, 72, 216, 98, fill="#1b1b1b", outline="")
    assert canvas.create_rectangle.call_args_list == [label]
    text = mock.call(108, 85, text="Search", fill="#ffffff")
    assert canvas.create_text.call_args_list == [text]


def test_a_blank_label_draws_no_text():
    canvas = mock.MagicMock()
    pointer.draw(canvas, (0, 0, 100, 40), (0, 46, 100, 26), "   ")
    assert not canvas.create_text.called


# --- click-through -----------------------------------------------------------
def test_click_through_adds_every_style_bit_that_passes_clicks_on():
    """WS_EX_TRANSPARENT for the clicks, LAYERED so the transparent colour works, TOOLWINDOW and NOACTIVATE to keep it
    out of taskbar and focus."""
    u = mock.MagicMock()
    u.GetWindowLongW.return_value = 0x40000  # a style bit was already set; existing bits stay set
    pointer.click_through(u, 42)
    assert u.GetWindowLongW.call_args == mock.call(42, -20)  # GWL_EXSTYLE
    hwnd, index, style = u.SetWindowLongW.call_args.args
    assert (hwnd, index) == (42, -20) and style == 0x40000 | 0x80 | 0x20 | 0x80000 | 0x08000000


# --- main ---------------------------------------------------------------------
def fake_tk():
    """Models the overlay tests' fake Tk: a window handle like Windows gives back and a 1920x1080 screen."""
    tk = mock.MagicMock()
    tk.TclError = RuntimeError
    root = tk.Tk.return_value
    root.winfo_screenwidth.return_value = 1920
    root.winfo_screenheight.return_value = 1080
    root.wm_frame.return_value = "0x2a"  # the handle click_through must receive, as a hex string
    return tk


def fake_user32(metrics=(0, 0, 1920, 1080)):
    """user32 with one 1920x1080 screen as the virtual screen (GetSystemMetrics 76 to 79), unless told otherwise."""
    u = mock.MagicMock()
    u.GetWindowLongW.return_value = 0  # no style bit was set before; the OR expression is then plain ints
    u.GetSystemMetrics.side_effect = lambda i: dict(zip((76, 77, 78, 79), metrics, strict=True))[i]
    return u


def test_main_makes_a_click_through_marker_that_closes_itself():
    """Window over frame and label together, click-through styles on its handle, and one close after seconds*1000."""
    tk = fake_tk()
    u = fake_user32()
    assert pointer.main(["iris.pointer", "100", "100", "200", "50", "4", "Search"], tk, u) == 0
    root, canvas = tk.Tk.return_value, tk.Canvas.return_value
    root.overrideredirect.assert_called_once_with(True)  # borderless: nothing to click on the window itself
    root.title.assert_called_once_with("Iris pointer")  # Iris's own window list skips this title
    assert mock.call("-topmost", True) in root.attributes.call_args_list
    assert mock.call("-transparentcolor", "#010203") in root.attributes.call_args_list
    root.geometry.assert_called_once_with("216x98+92+92")  # frame plus its label below: 92,92 to 308,190
    tk.Canvas.assert_called_once_with(root, width=216, height=98, bg="#010203", highlightthickness=0, bd=0)
    frame_line = mock.call(2, 2, 214, 2, 214, 64, 2, 64, 2, 2, width=4, fill="#ff4f5e")  # drawn at window origin
    assert canvas.create_line.call_args_list == [frame_line]
    text = mock.call(108, 85, text="Search", fill="#ffffff")
    assert canvas.create_text.call_args_list == [text]
    root.deiconify.assert_called_once_with()  # mapped once so Windows gives it a handle...
    root.update.assert_called_once_with()     # ...and given time to create it, before its style is changed
    u.GetWindowLongW.assert_called_once_with(42, -20)  # the handle from wm_frame(), "0x2a" in decimal
    hwnd, index, style = u.SetWindowLongW.call_args.args
    assert (hwnd, index) == (42, -20) and style == 0x80 | 0x20 | 0x80000 | 0x08000000  # the four bits on a clean window
    root.after.assert_called_once_with(4000, root.destroy)
    root.mainloop.assert_called_once_with()


def test_main_reads_a_label_with_spaces_and_clamps_negative_seconds():
    tk = fake_tk()
    argv = ["iris.pointer", "0", "0", "10", "10", "-2", "OK, got it"]
    assert pointer.main(argv, tk, fake_user32()) == 0
    root = tk.Tk.return_value
    ms, close = root.after.call_args.args
    assert ms == 0 and callable(close)  # negative seconds mean: close at once, never before zero
    text = tk.Canvas.return_value.create_text.call_args.kwargs["text"]
    assert text == "OK, got it"


def test_main_refuses_bad_numbers(capsys):
    assert pointer.main(["iris.pointer", "left", "100", "200", "50", "4"], fake_tk(), mock.MagicMock()) == 2
    assert pointer.main(["iris.pointer", "100"], None, None) == 2  # too few arguments: nothing is drawn at all
    assert capsys.readouterr().err.count("\n") == 2


def test_layout_keeps_a_label_below_when_it_fits_to_the_last_pixel():
    # frame 92..158, label 164..190: a 190 px tall screen holds it exactly, so it stays below the frame
    assert pointer.layout(100, 100, 200, 50, 1920, 190)["label"] == (92, 164, 216, 26)
    assert pointer.layout(100, 100, 200, 50, 1920, 189)["label"] == (92, 60, 216, 26)  # one pixel less: above


def test_running_the_module_with_bad_numbers_exits_2_without_a_window(monkeypatch):
    # the `python -m iris.pointer` entry: bad arguments stop before any Tk window is made
    import runpy
    import sys

    monkeypatch.setattr(sys, "argv", ["iris.pointer", "a", "b", "c", "d", "e", "label"])
    monkeypatch.delitem(sys.modules, "iris.pointer", raising=False)  # run_module warns when it is already imported
    try:
        runpy.run_module("iris.pointer", run_name="__main__")
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("the module did not exit")


def test_a_control_on_a_monitor_left_of_the_primary_keeps_its_own_place():
    # this PC: a 1920 px monitor left of the primary, so the virtual screen starts at x -1920 and y -851
    tk = fake_tk()
    u = fake_user32((-1920, -851, 4920, 1931))
    assert pointer.main(["iris.pointer", "-1500", "200", "200", "50", "4", "Hier"], tk, u) == 0
    tk.Tk.return_value.geometry.assert_called_once_with("216x98+-1508+192")  # not pinned to x 0 of the primary


def test_without_user32_the_tk_screen_is_the_whole_screen():
    tk = fake_tk()
    assert pointer.main(["iris.pointer", "100", "100", "200", "50", "4", "Search"], tk, None) == 0
    tk.Tk.return_value.geometry.assert_called_once_with("216x98+92+92")
