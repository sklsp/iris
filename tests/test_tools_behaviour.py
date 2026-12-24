"""Behavioural tests for iris/tools.py with fakes only (no desktop, no GPU, no network).

Covers the paths the existing suite bypasses by patching tools._window /
tools._scroll_at / tools._get_json directly: the real _desktop/_window plumbing,
read_window/_value/_control/click/type_text against an injected fake pywinauto,
system_data/system_status with a fake psutil and nvidia-smi, _get_json over a
fake urlopen, open_app, the ctypes wheel helper, the trash name-collision loop
and concept_sites timeouts.
"""

import ctypes
import json
import os
import subprocess
import time
import types
from pathlib import Path
from typing import cast

import pytest

from iris import tools


# --- system_data / system_status (fake psutil + nvidia-smi) -------------------
class _FakeVM:
    used = 8 * 2**30
    total = 16 * 2**30


def _install_fake_psutil(monkeypatch, cpu=43.0):
    calls: list[float | None] = []

    mod = types.ModuleType("psutil")

    def fake_cpu_percent(interval=None):
        calls.append(interval)
        return cpu

    monkeypatch.setattr(mod, "virtual_memory", lambda: _FakeVM(), raising=False)
    monkeypatch.setattr(mod, "cpu_percent", fake_cpu_percent, raising=False)
    monkeypatch.setattr(tools, "psutil", mod)  # system_data uses the module-level name now
    return calls


def _fake_nvidia(monkeypatch, stdout):
    seen: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(cmd, **kw):
        seen.append((cmd, kw))
        return types.SimpleNamespace(stdout=stdout)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return seen


def test_system_data_reports_cpu_ram_and_gpus(monkeypatch):
    cpu_calls = _install_fake_psutil(monkeypatch)
    seen = _fake_nvidia(monkeypatch, "0, NVIDIA GeForce RTX 3090, 75, 10240, 24576, 68\n")

    d = tools.system_data()

    assert d["cpu_percent"] == 43.0 and cpu_calls == [None]
    assert d["ram_used_gb"] == pytest.approx(8.0) and d["ram_total_gb"] == pytest.approx(16.0)
    assert d["gpus"] == [{"index": 0, "name": "NVIDIA GeForce RTX 3090", "load_percent": 75.0,
                          "vram_used_mib": 10240.0, "vram_total_mib": 24576.0, "temp_c": 68.0}]
    cmd, kw = seen[0]
    assert cmd[:1] == ["nvidia-smi"] and kw["timeout"] == 10 and kw["capture_output"] is True


def test_system_data_reports_no_gpus_when_nvidia_smi_is_missing(monkeypatch):
    _install_fake_psutil(monkeypatch)

    def boom(cmd, **kw):
        raise OSError("nvidia-smi not found")

    monkeypatch.setattr(subprocess, "run", boom)
    assert tools.system_data()["gpus"] == []


def test_system_status_lists_each_gpu(monkeypatch):
    _install_fake_psutil(monkeypatch)
    _fake_nvidia(monkeypatch, "0, RTX 3090, 75, 10240, 24576, 68\n")
    assert tools.system_status() == (
        "CPU 43%, RAM 8.0/16.0 GB\n"
        "GPU0 RTX 3090: 75% load, VRAM 10240/24576 MiB (14336 free), 68 C")


def test_system_status_says_nvidia_unavailable(monkeypatch):
    _install_fake_psutil(monkeypatch)

    def boom(cmd, **kw):
        raise OSError("no nvidia-smi")

    monkeypatch.setattr(subprocess, "run", boom)
    assert tools.system_status() == "CPU 43%, RAM 8.0/16.0 GB\nGPU: nvidia-smi not available"


# --- _get_json over a fake urlopen ---------------------------------------------
class _Resp:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_get_json_fetches_comfy_stats_and_queue(monkeypatch):
    payloads = {
        "http://127.0.0.1:8188/system_stats": {"system": {"comfyui_version": "3.2"}},
        "http://127.0.0.1:8188/queue": {"queue_running": [1, 2], "queue_pending": [3]},
    }
    seen = []

    def fake_urlopen(url, timeout=None):
        seen.append((url, timeout))
        return _Resp(payloads[url])

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.delenv("IRIS_COMFY_URL", raising=False)

    assert tools.comfy_status() == "ComfyUI 3.2 is running. Queue: 2 running, 1 waiting."
    assert [u for u, _ in seen] == ["http://127.0.0.1:8188/system_stats",
                                    "http://127.0.0.1:8188/queue"]
    assert all(t == 3 for _, t in seen)


# --- journal_today skips blank lines --------------------------------------------
def test_journal_today_skips_blank_lines(tmp_path, monkeypatch):
    p = tmp_path / "journal.jsonl"
    lines = [json.dumps({"event": "request", "t": "2026-10-17T09:00:00"}), "",
             json.dumps({"event": "tool", "outcome": "ok", "t": "2026-10-17T09:00:05"})]
    p.write_text("\n".join(lines) + "\n\n", encoding="utf-8")  # blank line inside and at the end
    monkeypatch.setenv("IRIS_JOURNAL", str(p))

    assert tools.journal_today("2026-10-17") == (
        "Today: 1 requests, 1 tool calls (1 ok, 0 refused, 0 declined, 0 errors).")


# --- the UI layer (fake pywinauto injected into sys.modules) -------------------
class FakeControl:
    def __init__(self, text="", kind="Button", value=None, iface_raises=False,
                 text_raises=False, invoke_fails=False):
        self.text = text
        self.kind = kind
        self._value = value
        self.iface_raises = iface_raises
        self.text_raises = text_raises
        self.invoke_fails = invoke_fails
        self.invoke_calls = 0
        self.click_input_calls = 0
        self.keys = []

    def window_text(self):
        if self.text_raises:
            raise RuntimeError("control vanished")
        return self.text

    @property
    def element_info(self):
        return types.SimpleNamespace(control_type=self.kind)

    @property
    def iface_value(self):
        if self.iface_raises:
            raise RuntimeError("no Value pattern")
        return types.SimpleNamespace(CurrentValue=self._value)

    def invoke(self):
        self.invoke_calls += 1
        if self.invoke_fails:
            raise RuntimeError("Invoke not supported")

    def click_input(self):
        self.click_input_calls += 1

    def type_keys(self, keys, **kw):
        self.keys.append((keys, kw))


class FakeWindow:
    def __init__(self, title="Notepad", controls=()):
        self.title = title
        self.controls = list(controls)
        self.focus_calls = 0
        self.keys = []

    def window_text(self):
        return self.title

    def set_focus(self):
        self.focus_calls += 1

    def descendants(self):
        return list(self.controls)

    def rectangle(self):
        class R:
            left, top, right, bottom = 0, 0, 800, 600

        return R()

    def type_keys(self, keys, **kw):
        self.keys.append((keys, kw))


class FakeDesktop:
    def __init__(self, windows=()):
        self._windows = list(windows)

    def windows(self):
        return self._windows


def _install_desktop(monkeypatch, desktop):
    """The desktop whose windows() _windows lists (the real one asks EnumWindows; see test_tools_desktop.py)."""
    seen: dict[str, int] = {}

    def fake_desktop():
        seen["asked"] = seen.get("asked", 0) + 1
        return desktop

    monkeypatch.setattr(tools, "_desktop", fake_desktop)
    return seen


def test_list_windows_skips_blank_titles(monkeypatch):
    seen = _install_desktop(monkeypatch, FakeDesktop(
        [FakeWindow("Notepad"), FakeWindow("   "), FakeWindow("Chrome - Docs")]))

    assert tools.list_windows() == "Notepad\nChrome - Docs"
    assert seen["asked"] == 1


def test_list_windows_reports_when_nothing_is_open(monkeypatch):
    _install_desktop(monkeypatch, FakeDesktop())
    assert tools.list_windows() == "(no windows)"


def test_window_lookup_matches_case_insensitive_substring_and_raises_when_absent(monkeypatch):
    win = FakeWindow("Notepad")
    _install_desktop(monkeypatch, FakeDesktop([win]))

    assert tools._window("notepad") is win
    with pytest.raises(LookupError):
        tools._window("paint")


def test_read_window_shows_values_empty_fields_and_named_controls(monkeypatch):
    edit = FakeControl(text="Title", kind="Edit", value="hello world")
    empty_edit = FakeControl(text="Some field", kind="Edit", value=None)
    button = FakeControl(text="OK", kind="Button")
    pane = FakeControl(text="", kind="Pane")  # unnamed non-edit control: skipped
    win = FakeWindow("Notepad", [edit, empty_edit, button, pane])
    _install_desktop(monkeypatch, FakeDesktop([win]))

    assert tools.read_window("notepad") == (
        "Window: Notepad\n"
        "Edit: Title = 'hello world'\n"
        "Edit: Some field (empty)\n"
        "Button: OK")


def test_read_window_truncates_at_max_controls(monkeypatch):
    controls = [FakeControl(text=f"B{i}", kind="Button") for i in range(tools.MAX_CONTROLS + 5)]
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Big", controls)]))

    lines = tools.read_window("big").splitlines()

    assert lines[0] == "Window: Big"
    assert lines[-1] == "... (truncated)"
    assert sum(1 for line in lines if line.startswith("Button:")) == tools.MAX_CONTROLS


def test_value_prefers_iface_then_window_text_then_empty():
    ok = FakeControl(text="t", value="abc")
    no_iface = FakeControl(text="fallback text", iface_raises=True)
    dead = FakeControl(text="", iface_raises=True, text_raises=True)

    assert tools._value(ok) == "abc"
    assert tools._value(no_iface) == "fallback text"
    assert tools._value(dead) == ""


def test_control_prefers_exact_match_and_raises_when_absent(monkeypatch):
    save = FakeControl(text="Save", kind="Button")
    save_as = FakeControl(text="Save As", kind="MenuItem")
    win = FakeWindow("Notepad", [save, save_as])
    _install_desktop(monkeypatch, FakeDesktop([win]))

    assert tools._control(win, "SAVE") is save  # exact match wins over substring
    with pytest.raises(LookupError):
        tools._control(win, "open")


def test_click_invokes_when_supported(monkeypatch):
    ok = FakeControl(text="OK", kind="Button")
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Notepad", [ok])]))

    assert tools.click("notepad", "ok") == "clicked Button 'OK'\nafter: no visible change"
    assert ok.invoke_calls == 1 and ok.click_input_calls == 0


def test_click_falls_back_to_real_click_when_invoke_fails(monkeypatch):
    stubborn = FakeControl(text="Go", kind="Button", invoke_fails=True)
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Notepad", [stubborn])]))

    assert tools.click("notepad", "go") == "clicked Button 'Go'\nafter: no visible change"
    assert stubborn.invoke_calls == 1 and stubborn.click_input_calls == 1


def test_a_partial_name_never_clicks_or_types_into_a_send_pay_or_password_control(monkeypatch):
    send = FakeControl(text="Send", kind="Button")
    field = FakeControl(text="Wachtwoord", kind="Edit")
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Mail", [send, field])]))
    with pytest.raises(LookupError, match="'Sen' matches the control 'Send'; use its full name"):
        tools.click("mail", "Sen")  # judged as a confirm click on "Sen", but it would press Send
    with pytest.raises(LookupError, match="use its full name"):
        tools.type_text("mail", "x", into="Wacht")
    assert send.invoke_calls == 0 and send.click_input_calls == 0 and field.keys == []
    # named in full, the tier saw it (and said NEVER)
    assert tools.click("mail", "Send") == "clicked Button 'Send'\nafter: no visible change"


def test_type_text_escapes_and_targets_named_field(monkeypatch):
    field = FakeControl(text="Name", kind="Edit")
    win = FakeWindow("Notepad", [field])
    _install_desktop(monkeypatch, FakeDesktop([win]))

    out = tools.type_text("notepad", "hi {x}", into="name", replace=True)

    assert out == "typed 6 characters into 'name'\nafter: no visible change"
    assert win.focus_calls == 1
    assert field.keys == [("^a{BACKSPACE}", {}),
                          ("hi {{}x{}}", {"with_spaces": True, "with_newlines": True, "pause": 0.01})]


def test_type_text_without_into_types_into_the_window(monkeypatch):
    win = FakeWindow("Notepad")
    _install_desktop(monkeypatch, FakeDesktop([win]))

    out = tools.type_text("notepad", "plain")

    assert out == "typed 5 characters into 'Notepad'\nafter: no visible change"
    assert win.keys == [("plain", {"with_spaces": True, "with_newlines": True, "pause": 0.01})]


# --- replace=true sets the text through the UIA Value pattern when it can ------
class FakeValueEdit(FakeControl):
    """An Edit whose iface_value models a real UIA Value pattern: SetValue replaces CurrentValue at once and is
    recorded; a read-only field makes SetValue raise like COM does."""

    def __init__(self, text="", value=None, read_only=False, set_raises=False, no_pattern=False):
        super().__init__(text=text, kind="Edit", value=value)
        self.read_only = read_only
        self.set_raises = set_raises
        self.no_pattern = no_pattern
        self.set_values: list[str] = []

    @property
    def iface_value(self):
        if self.no_pattern:  # a control without the pattern raises on the attribute itself, like pywinauto does
            raise RuntimeError("no Value pattern")
        edit = self

        class _Value:
            CurrentIsReadOnly = edit.read_only

            @property
            def CurrentValue(self):
                return edit._value

            def SetValue(self, text):  # COM names the method this way; we mirror it exactly
                if edit.set_raises:
                    raise RuntimeError("SetValue refused")
                edit.set_values.append(text)
                edit._value = text  # a real pattern changes the value at once

        return _Value()


def test_replace_uses_set_value_once_and_never_types_keys(monkeypatch):
    field = FakeValueEdit(text="Name", value="old")
    win = FakeWindow("Notepad", [field])
    _install_desktop(monkeypatch, FakeDesktop([win]))

    out = tools.type_text("notepad", "new text", into="name", replace=True)

    assert field.set_values == ["new text"]  # one SetValue with the whole text...
    assert field.keys == []  # ...and not a single key pressed
    assert tools._value(field) == "new text"  # the pattern shows the new value to read_window right away
    assert out == ("typed 8 characters into 'name'\n"
                   "after: + Edit: Name = 'new text'\n- Edit: Name = 'old'")


def test_replace_falls_back_to_keys_on_a_read_only_field(monkeypatch):
    field = FakeValueEdit(text="Name", value="locked", read_only=True)
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Notepad", [field])]))

    out = tools.type_text("notepad", "abc", into="name", replace=True)

    assert field.set_values == []  # SetValue was never attempted: CurrentIsReadOnly said no first
    assert field.keys == [("^a{BACKSPACE}", {}), ("abc", {"with_spaces": True, "with_newlines": True, "pause": 0.01})]
    assert out == "typed 3 characters into 'name'\nafter: no visible change"


def test_replace_falls_back_to_keys_without_a_value_pattern(monkeypatch):
    field = FakeValueEdit(text="Name", value=None, no_pattern=True)
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Notepad", [field])]))

    tools.type_text("notepad", "abc", into="name", replace=True)

    assert field.set_values == []
    assert field.keys == [("^a{BACKSPACE}", {}), ("abc", {"with_spaces": True, "with_newlines": True, "pause": 0.01})]


def test_replace_false_never_uses_set_value(monkeypatch):
    field = FakeValueEdit(text="Name", value="old")
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Notepad", [field])]))

    tools.type_text("notepad", "more", into="name")  # replace defaults to False: the text is appended by typing

    assert field.set_values == []
    assert field.keys == [("more", {"with_spaces": True, "with_newlines": True, "pause": 0.01})]


def test_replace_falls_back_to_keys_when_set_value_raises(monkeypatch):
    field = FakeValueEdit(text="Name", value="old", set_raises=True)
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Notepad", [field])]))

    tools.type_text("notepad", "abc", into="name", replace=True)

    assert field.set_values == []  # nothing landed through the pattern...
    assert tools._value(field) == "old"
    assert field.keys == [("^a{BACKSPACE}", {}), ("abc", {"with_spaces": True, "with_newlines": True, "pause": 0.01})]


# --- wait_for polls until a window or text is there -----------------------------
class _WaitClock:
    """A clock and a sleep that move together: every sleep advances the clock by what it was asked to wait."""

    def __init__(self):
        self.t = 100.0

    def now(self):
        return self.t

    def nap(self, seconds):
        self.t += float(seconds)


def test_wait_for_found_at_once(monkeypatch):
    clock = _WaitClock()
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Chrome - Docs")]))

    out = tools.wait_for("docs", sleep=clock.nap, clock=clock.now)

    assert out == "found Chrome - Docs"  # the full title, not the part that matched


def test_wait_for_found_on_the_third_poll(monkeypatch):
    clock = _WaitClock()
    win = FakeWindow("Notepad")
    polls: list[int] = []

    def fake_windows():  # the window only appears on the third poll, like an app still starting up
        polls.append(len(polls) + 1)
        return [win] if len(polls) >= 3 else []

    monkeypatch.setattr(tools, "_windows", fake_windows)

    out = tools.wait_for("notepad", sleep=clock.nap, clock=clock.now)

    assert out == "found Notepad"
    assert polls == [1, 2, 3]


def test_wait_for_text_found_only_after_the_read_changes(monkeypatch):
    clock = _WaitClock()
    reads = ["Loading...", "Document saved"]
    asked: list[str] = []

    def fake_read(w):
        asked.append(w.window_text())
        return reads[min(len(asked), len(reads)) - 1]

    monkeypatch.setattr(tools, "_read", fake_read)
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Notepad")]))

    out = tools.wait_for("notepad", "saved", sleep=clock.nap, clock=clock.now)

    assert asked == ["Notepad", "Notepad"]  # the first read had no text; the second one did
    assert out == "found Notepad\nDocument saved"


def test_wait_for_times_out_with_text(monkeypatch):
    clock = _WaitClock()
    monkeypatch.setattr(tools, "_windows", lambda: [FakeWindow("Chrome")])
    monkeypatch.setattr(tools, "read_window", lambda title: "still loading")

    out = tools.wait_for("chrome", "ready", seconds=1.0, sleep=clock.nap, clock=clock.now)

    assert out == ("error: chrome did not show ready within 1 s; it may still be loading, or ask the user")


def test_wait_for_times_out_without_text_and_clamps_seconds_up(monkeypatch):
    clock = _WaitClock()
    monkeypatch.setattr(tools, "_windows", list)

    out = tools.wait_for("chrome", seconds=0.01, sleep=clock.nap, clock=clock.now)  # below the floor of 0.5 s

    assert out == "error: chrome did not show within 0.5 s; it may still be loading, or ask the user"


def test_wait_for_clamps_seconds_down_to_thirty(monkeypatch):
    clock = _WaitClock()
    monkeypatch.setattr(tools, "_windows", list)

    out = tools.wait_for("chrome", seconds=99, sleep=clock.nap, clock=clock.now)  # above the ceiling of 30 s

    assert out == "error: chrome did not show within 30 s; it may still be loading, or ask the user"


def test_wait_for_matches_window_and_text_case_insensitively(monkeypatch):
    clock = _WaitClock()
    field = FakeControl(text="Status", kind="Edit", value="Ready")
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Chrome - Docs", [field])]))

    out = tools.wait_for("CHROME", "ready", sleep=clock.nap, clock=clock.now)

    assert out == ("found Chrome - Docs\n"
                   "Window: Chrome - Docs\n"
                   "Edit: Status = 'Ready'")


def test_wait_for_reads_each_matching_window_itself(monkeypatch):
    # two windows match "notepad"; only the second shows the text, so its own title and read come back
    clock = _WaitClock()
    first = FakeWindow("Notepad", [FakeControl(text="Loading", kind="Text")])
    second = FakeWindow("*Notepad", [FakeControl(text="Saved", kind="Text")])
    _install_desktop(monkeypatch, FakeDesktop([first, second]))

    out = tools.wait_for("notepad", "saved", sleep=clock.nap, clock=clock.now)

    assert out == "found *Notepad\nWindow: *Notepad\nText: Saved"


def test_wait_for_skips_other_windows_and_one_that_vanishes_mid_read(monkeypatch):
    # an unrelated window is passed over; the first match is gone when it is read, so the second match answers
    clock = _WaitClock()
    gone = FakeWindow("Notepad (closing)")
    other = FakeWindow("Chrome")
    alive = FakeWindow("Notepad", [FakeControl(text="Saved", kind="Text")])
    real_read = tools._read

    def read(w):
        if w is gone:
            raise RuntimeError("window closed")
        return real_read(w)

    monkeypatch.setattr(tools, "_read", read)
    monkeypatch.setattr(tools, "_windows", lambda: [other, gone, alive])

    assert tools.wait_for("notepad", "saved", sleep=clock.nap, clock=clock.now) == (
        "found Notepad\nWindow: Notepad\nText: Saved")


def test_wait_for_caps_the_read_at_1500_characters(monkeypatch):
    clock = _WaitClock()
    monkeypatch.setattr(tools, "_windows", lambda: [FakeWindow("Big")])
    monkeypatch.setattr(tools, "_read", lambda w: "x" * 2000)

    out = tools.wait_for("big", "x", sleep=clock.nap, clock=clock.now)

    assert out == "found Big\n" + "x" * 1500


def test_wait_for_ends_on_a_cancel_and_sleeps_no_more(monkeypatch):
    # the window never shows: only the cancel check can end this wait, and it must do so before any further sleep
    clock = _WaitClock()
    polls: list[int] = []

    def fake_windows():  # counts polls; nothing ever matches "notepad"
        polls.append(len(polls) + 1)
        return [FakeWindow("Chrome")]

    def cancelled_after_two_polls():  # False while the first two polls run, True from the third on
        return len(polls) > 2

    sleeps: list[float] = []

    def nap(seconds):
        sleeps.append(float(seconds))
        clock.nap(seconds)

    monkeypatch.setattr(tools, "_windows", fake_windows)
    monkeypatch.setattr(tools, "cancelled", cancelled_after_two_polls)

    out = tools.wait_for("notepad", seconds=30, sleep=nap, clock=clock.now)

    assert out == "error: cancelled by the user"
    assert polls == [1, 2, 3]  # three polls ran; the third one saw the cancel
    assert sleeps == [0.25, 0.25]  # and it slept only between them: no sleep after the cancel was seen


# --- _settled / _changes (actions report what changed) --------------------------
def test_settled_stops_when_two_reads_match():
    answers = ["a", "b", "b"]
    asked: list[str] = []

    def fake_read(title):
        asked.append(title)
        return answers[len(asked) - 1]

    out = tools._settled("Notepad", read=fake_read, sleep=lambda s: None, clock=lambda: 0.0)

    assert out == "b"
    assert asked == ["Notepad", "Notepad", "Notepad"]  # three reads: a, then b twice in a row


def test_settled_gives_up_after_1_5_seconds_when_the_window_never_settles():
    class FakeClock:  # advances 0.5 s on every call, so the loop ends by time alone
        def __init__(self):
            self.t = 100.0

        def __call__(self):
            now = self.t
            self.t += 0.5
            return now

    asked: list[int] = []

    def fake_read(title):
        asked.append(len(asked) + 1)
        return f"frame {len(asked)}"  # never the same twice, so equality can never end the loop

    out = tools._settled("Notepad", read=fake_read, sleep=lambda s: None, clock=FakeClock())

    assert out == "frame 3"  # the first read plus two more before the 1.5 s ran out
    assert len(asked) == 3


def test_settled_returns_empty_when_the_window_is_gone():
    def gone(title):
        raise LookupError("no window whose title contains 'Notepad'")

    assert tools._settled("Notepad", read=gone, sleep=lambda s: None, clock=lambda: 0.0) == ""


def test_settled_returns_empty_when_the_window_vanishes_midway():
    calls: list[str] = []

    def gone_after_first_read(title):
        calls.append(title)
        if len(calls) == 1:
            return "Window: Notepad"
        raise LookupError("no window")

    assert tools._settled("Notepad", read=gone_after_first_read, sleep=lambda s: None, clock=lambda: 0.0) == ""


def test_changes_lists_added_and_removed_lines():
    before = "Window: A\nButton: OK"
    after = "Window: A\nButton: Go\nEdit: Name = 'hi'"

    assert tools._changes(before, after, ["A"], ["A"]) == "+ Button: Go\n+ Edit: Name = 'hi'\n- Button: OK"


def test_changes_reports_a_new_window():
    same = "Window: A"

    assert tools._changes(same, same, ["A", "B"], ["A", "B", "Calculator"]) == "new window: Calculator"


def test_changes_keeps_exactly_25_lines_before_it_cuts():
    after = "\n".join(["Window: Big"] + [f"L{i}" for i in range(25)])
    assert tools._changes("Window: Big", after, [], []).splitlines() == [f"+ L{i}" for i in range(25)]
    after26 = "\n".join(["Window: Big"] + [f"L{i}" for i in range(26)])
    assert tools._changes("Window: Big", after26, [], []).splitlines()[-2:] == ["+ L24", "... (more)"]


def test_changes_says_the_window_closed():
    assert tools._changes("Window: A", "", [], []) == "the window closed"


def test_changes_names_the_new_title_when_the_window_was_renamed():
    # Notepad after a save: the old title is gone and the window comes back under the file's name
    assert tools._changes("Window: Naamloos - Kladblok", "", ["Naamloos - Kladblok"],
                          ["boodschappen.txt - Kladblok"]) == (
        "the window closed\nnew window: boodschappen.txt - Kladblok")


def test_changes_says_no_visible_change():
    same = "Window: A\nButton: OK"

    assert tools._changes(same, same, ["A"], ["A"]) == "no visible change"


def test_changes_caps_at_25_lines_then_says_more():
    before = "Window: Big"
    after = "\n".join(["Window: Big"] + [f"L{i}" for i in range(30)])

    out = tools._changes(before, after, ["Big"], ["Big"])

    assert out.splitlines() == [f"+ L{i}" for i in range(25)] + ["... (more)"]


def test_click_reports_what_the_window_gained(monkeypatch):
    go = FakeControl(text="Go", kind="Button")
    win = FakeWindow("Notepad", [go])
    _install_desktop(monkeypatch, FakeDesktop([win]))

    def invoke():  # the click makes the app add a control, as saving does
        go.invoke_calls += 1
        win.controls.append(FakeControl(text="Saved", kind="Text"))

    monkeypatch.setattr(go, "invoke", invoke)

    assert tools.click("notepad", "go") == "clicked Button 'Go'\nafter: + Text: Saved"


def test_escape_keys_wraps_every_special_character():
    # re.sub wraps each special char: { -> {{}, } -> {}} (pywinauto literal-brace form)
    assert tools._escape_keys("a{b}+c^d%e~f(g)h") == "a{{}b{}}{+}c{^}d{%}e{~}f{(}g{)}h"


# --- open_app -------------------------------------------------------------------
def test_open_app_uses_shell_execute(monkeypatch):
    started: list[str] = []

    def fake_startfile(name):
        started.append(name)

    monkeypatch.setattr(os, "startfile", fake_startfile)

    assert tools.open_app("notepad") == "started 'notepad'"
    assert started == ["notepad"]


# --- _scroll_at (ctypes stubbed so the real mouse is never touched) -------------
def test_scroll_at_moves_cursor_and_spins_the_wheel(monkeypatch):
    class User32:
        def __init__(self):
            self.pos = []
            self.wheel = []

        def SetCursorPos(self, x, y):
            self.pos.append((x, y))

        def mouse_event(self, flags, dx, dy, data):
            self.wheel.append((flags, dx, dy, data))

    class Windll:
        user32 = User32()

    windll = Windll()
    monkeypatch.setattr(ctypes, "windll", windll)
    tools._scroll_at(10, 20, -240)

    assert windll.user32.pos == [(10, 20)]
    assert windll.user32.wheel == [(0x0800, 0, -240, 0)]


# --- _under ---------------------------------------------------------------------
def test_under_handles_unresolvable_roots():
    class BadRoot:
        def resolve(self):
            raise OSError("cannot resolve")

    assert tools._under(Path.home() / "a", Path.home()) is True
    assert tools._under(Path("C:/x"), cast(Path, BadRoot())) is False  # a root whose resolve() blows up


# --- trash_file name collision ----------------------------------------------------
def test_trash_file_renames_on_collision(tmp_path, monkeypatch):
    monkeypatch.setenv("IRIS_TRASH_DIR", str(tmp_path / "trash"))
    monkeypatch.setattr(time, "strftime", lambda fmt: "20261023-120000")

    f = tmp_path / "report.txt"
    f.write_text("data")
    first = Path(tmp_path) / "trash" / "20261023-120000_report.txt"
    first.parent.mkdir(parents=True, exist_ok=True)
    first.write_text("older trashed file")

    tools.trash_file(str(f))

    assert not f.exists()
    second = Path(tmp_path) / "trash" / "20261023-120000_1_report.txt"
    assert second.read_text(encoding="utf-8") == "data"
    meta = json.loads((second.parent / (second.name + ".json")).read_text(encoding="utf-8"))
    assert meta["original"] == str(f.resolve())


# --- concept_sites timeout ---------------------------------------------------------
def test_concept_sites_reports_timeout(tmp_path, monkeypatch):
    (tmp_path / ".venv" / "Scripts").mkdir(parents=True)
    (tmp_path / ".venv" / "Scripts" / "python.exe").write_bytes(b"")

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 120)

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setenv("IRIS_CONCEPTKIT_DIR", str(tmp_path))
    assert tools.concept_sites() == "error: conceptkit took longer than 2 minutes; try again later"


# --- _control kind prefix ---------------------------------------------------------
def test_control_accepts_a_name_copied_with_its_kind_from_read_window(monkeypatch):
    item = FakeControl(text="Blank document", kind="ListItem")
    win = FakeWindow("Word", [item])
    _install_desktop(monkeypatch, FakeDesktop([win]))

    assert tools._control(win, "ListItem: Blank document") is item
    assert tools.click("word", "ListItem: Blank document") == (
        "clicked ListItem 'Blank document'\nafter: no visible change")


def test_a_name_that_really_starts_with_a_kind_word_still_matches_first(monkeypatch):
    labeled = FakeControl(text="Text: Arial", kind="Text")
    plain = FakeControl(text="Arial", kind="ComboBox")
    win = FakeWindow("Word", [labeled, plain])
    _install_desktop(monkeypatch, FakeDesktop([win]))

    assert tools._control(win, "Text: Arial") is labeled  # the name as given wins


def test_an_unknown_prefix_is_not_stripped(monkeypatch):
    item = FakeControl(text="Blank document", kind="ListItem")
    win = FakeWindow("Word", [item])
    _install_desktop(monkeypatch, FakeDesktop([win]))

    with pytest.raises(LookupError):
        tools._control(win, "Foo: Blank document")


def test_a_kind_prefix_never_hides_a_send_control(monkeypatch):
    send = FakeControl(text="Send", kind="Button")
    _install_desktop(monkeypatch, FakeDesktop([FakeWindow("Mail", [send])]))

    with pytest.raises(LookupError, match="use its full name"):
        tools.click("mail", "Button: Sen")  # the stripped name would press Send; the tier saw only "Sen"
    assert send.invoke_calls == 0 and send.click_input_calls == 0
    assert tools.click("mail", "Button: Send") == "clicked Button 'Send'\nafter: no visible change"
