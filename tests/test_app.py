"""iris.app: the desktop app. Mutexes, stop events and Job Objects are real (CI runs on Windows); pywebview and the
WinForms tray are fakes, so nothing opens a window or a tray icon."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest

from iris import app


def unique(prefix: str) -> str:
    return f"Local\\Iris-Test-{prefix}-{uuid.uuid4().hex}"


# --- Windows primitives ---------------------------------------------------------------------------------------------

def test_mutex_is_taken_once_and_seen_by_others():
    name = unique("mutex")
    assert not app.mutex_exists(name)
    handle = app.take_mutex(name)
    assert handle
    assert app.mutex_exists(name)
    assert app.take_mutex(name) is None  # the second taker learns it is already held


def test_stop_event_wakes_the_supervised_child(monkeypatch):
    calls = []
    monkeypatch.setattr("_thread.interrupt_main", lambda: calls.append("interrupted"))
    event = app.StopEvent()
    t = threading.Thread(target=app.quit_when_set, args=(event.name,), daemon=True)
    t.start()
    time.sleep(0.05)
    assert calls == []  # waits until the app asks
    event.set()
    t.join(5)
    assert calls == ["interrupted"]
    event.close()


def test_quit_when_set_without_an_app_returns_at_once(monkeypatch):
    monkeypatch.setattr("_thread.interrupt_main", lambda: pytest.fail("must not interrupt"))
    app.quit_when_set(unique("missing"))
    app.quit_when_set("")  # IRIS_STOP_EVENT unset


def test_job_ends_the_process_in_it():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                            creationflags=subprocess.CREATE_NO_WINDOW)
    job = app.Job()
    try:
        job.add(proc)
        job.kill()
        assert proc.wait(10) == 1
    finally:
        job.close()
        if proc.poll() is None:
            proc.kill()


def test_show_running_finds_nothing_for_an_unknown_title():
    assert app.show_running(f"Iris-test-{uuid.uuid4().hex}") is False


def test_show_running_restores_and_focuses_the_matching_window(monkeypatch):
    shown = []
    focused = []

    class FakeUser32:
        def GetWindowTextW(self, hwnd, buf, _n):
            buf.value = "Iris" if hwnd == 1 else "Not Iris"

        def GetClassNameW(self, hwnd, buf, _n):
            buf.value = "WindowsForms10.Window.8dc" if hwnd == 1 else "ConsoleWindowClass"

        def EnumWindows(self, callback, _lparam):
            for hwnd in (1, 2):
                if not callback(hwnd, 0):
                    break

        def ShowWindow(self, hwnd, how):
            shown.append((hwnd, how))

        def SetForegroundWindow(self, hwnd):
            focused.append(hwnd)

    fake = FakeUser32()
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, use_last_error=False: fake)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", lambda *args: (lambda fn: fn))
    monkeypatch.setattr(ctypes, "create_unicode_buffer", lambda n: SimpleNamespace(value=""))
    assert app.show_running("Iris") is True
    assert shown == [(1, 9)]
    assert focused == [1]


def test_app_id_groups_the_window_under_iris():
    app._set_app_id()  # only labels this test process for the taskbar
    buf = ctypes.c_wchar_p()
    ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(buf))
    assert buf.value == app.APP_ID


# --- the voice loop -------------------------------------------------------------------------------------------------

class FakeProc:
    def __init__(self):
        self.done = threading.Event()
        self.code = 0
        self.killed = False

    def wait(self):
        self.done.wait()
        return self.code

    def kill(self):
        self.killed = True
        self.code = 1
        self.done.set()


class FakeJob:
    def __init__(self):
        self.added, self.killed, self.closed = [], False, False

    def add(self, proc):
        self.added.append(proc)

    def kill(self):
        self.killed = True

    def close(self):
        self.closed = True


class FakeEvent:
    def __init__(self, proc_holder):
        self.name = "Local\\Iris-Stop-test"
        self.holder = proc_holder
        self.closed = False

    def set(self):  # the child quits cleanly when asked
        if self.holder.get("obeys", True):
            self.holder["proc"].done.set()

    def close(self):
        self.closed = True


def make_loop(holder: dict[str, Any], on_exit: Callable[[int, str], None] | None = None,
              mutex: str | None = None) -> app.VoiceLoop:
    def popen(cmd, **kw):
        holder["cmd"], holder["kw"] = cmd, kw
        holder["proc"] = FakeProc()
        return holder["proc"]

    def job():
        holder["job"] = FakeJob()
        return holder["job"]

    def event():
        holder["event"] = FakeEvent(holder)
        return holder["event"]

    return app.VoiceLoop(on_exit=on_exit, popen=popen, job=job, event=event, voice_mutex=mutex or unique("voice"))


def test_voice_loop_starts_one_supervised_child_in_a_job():
    h: dict[str, Any] = {}
    loop = make_loop(h)
    assert loop.start() == "Iris is listening."
    assert loop.running
    assert h["cmd"][-3:] == ["iris", "--voice", "--supervised"]
    assert h["kw"]["stdin"] == subprocess.DEVNULL  # never a pipe: see quit_when_set
    assert h["kw"]["env"]["IRIS_STOP_EVENT"] == "Local\\Iris-Stop-test"
    assert h["kw"]["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert h["job"].added == [h["proc"]]
    first = h["proc"]
    assert loop.start() == "Iris is listening." and h["proc"] is first  # a second start is a no-op
    loop.stop()
    assert not loop.running and h["job"].killed and h["job"].closed and h["event"].closed
    assert (app.log_dir() / "voice.log").exists()


def test_voice_loop_stop_kills_a_child_that_does_not_quit():
    h: dict[str, Any] = {"obeys": False}
    loop = make_loop(h)
    loop.start()
    loop.stop(seconds=0.05)
    assert h["proc"].killed and not loop.running


def test_stop_without_start_does_nothing():
    make_loop({}).stop()


def test_voice_loop_reports_an_unexpected_exit_with_the_last_log_lines():
    h: dict[str, Any] = {}
    exits = []
    loop = make_loop(h, on_exit=lambda code, lines: exits.append((code, lines)))
    loop.start()
    app.log_dir().joinpath("voice.log").write_text("loading\nboom: no microphone\n", encoding="utf-8")
    h["proc"].code = 3
    h["proc"].done.set()
    watcher = loop._watcher
    assert watcher is not None
    watcher.join(5)
    assert exits == [(3, "loading\nboom: no microphone")]
    assert not loop.running


def test_voice_loop_refuses_while_voice_mode_runs_in_a_terminal():
    name = unique("terminal")
    held = app.take_mutex(name)
    assert held
    h: dict[str, Any] = {}
    assert "already running in a terminal" in make_loop(h, mutex=name).start()
    assert "proc" not in h


def test_voice_log_rotates_once_it_is_big(monkeypatch):
    monkeypatch.setattr(app, "LOG_MAX_BYTES", 10)
    log = app.log_dir() / "voice.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("x" * 20, encoding="utf-8")
    h: dict[str, Any] = {}
    loop = make_loop(h)
    loop.start()
    loop.stop()
    assert (app.log_dir() / "voice.log.1").read_text(encoding="utf-8") == "x" * 20


# --- the tray -------------------------------------------------------------------------------------------------------

class Ev:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self, *args):
        for handler in self.handlers:
            handler(*args)


class Item:
    def __init__(self, text=""):
        self.Text = text
        self.Click = Ev()


class Menu:
    def __init__(self):
        self.Items = SimpleNamespace(added=[])
        self.Items.Add = self.Items.added.append
        self.Opening = Ev()
        self.Handle = 1

    def BeginInvoke(self, fn):
        fn()


class Icon:
    def __init__(self):
        self.DoubleClick = Ev()
        self.balloons = []
        self.Visible = False
        self.disposed = False

    def ShowBalloonTip(self, ms, title, text, kind):
        self.balloons.append(text)

    def Dispose(self):
        self.disposed = True


def fake_forms() -> SimpleNamespace:
    stop = threading.Event()

    class Thread:
        def __init__(self, fn):
            self.fn = fn

        def SetApartmentState(self, state):
            self.state = state

        def Start(self):
            threading.Thread(target=self.fn, daemon=True).start()

    return SimpleNamespace(Action=lambda fn: fn, Icon=lambda path: path, ApartmentState=SimpleNamespace(STA="sta"),
                           Thread=Thread, ThreadStart=lambda fn: fn,
                           Application=SimpleNamespace(Run=stop.wait, ExitThread=stop.set),
                           ContextMenuStrip=Menu, NotifyIcon=Icon, ToolStripMenuItem=Item,
                           ToolStripSeparator=lambda: "---", ToolTipIcon=SimpleNamespace(Info="info"))


def wait_for(cond, seconds=5.0):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_tray_menu_runs_the_app_actions_off_the_menu_thread():
    calls = []
    fake_app = SimpleNamespace(voice=SimpleNamespace(running=False), open=lambda: calls.append("open"),
                               toggle_listening=lambda: calls.append("listen"),
                               settings=lambda: calls.append("settings"), quit=lambda: calls.append("quit"))
    tray = app.Tray(cast(app.App, fake_app), fake_forms())
    tray.start()
    assert tray.icon.Visible and tray.icon.Text == "Iris"
    items = tray.menu.Items.added
    assert [getattr(i, "Text", i) for i in items] == ["Open Iris", "Start listening", "---", "Settings", "---",
                                                      "Quit Iris"]
    fake_app.voice.running = True
    tray.menu.Opening.fire(None, None)
    assert items[1].Text == "Stop listening"
    for i in (0, 1, 3, 5):
        items[i].Click.fire(None, None)
    tray.icon.DoubleClick.fire(None, None)
    assert wait_for(lambda: sorted(calls) == ["listen", "open", "open", "quit", "settings"])
    tray.notify("hello")
    assert tray.icon.balloons == ["hello"]
    tray.close()
    assert wait_for(lambda: tray.icon.disposed and not tray.icon.Visible)


def test_tray_notify_and_close_before_start_do_nothing():
    tray = app.Tray(cast(app.App, SimpleNamespace()), fake_forms())
    tray.notify("early")
    tray.close()


# --- the app --------------------------------------------------------------------------------------------------------

class FakeWindow:
    def __init__(self):
        self.events = SimpleNamespace(closing=Ev(), minimized=Ev(), restored=Ev(), maximized=Ev())
        self.calls = []

    def __getattr__(self, name):  # show, hide, restore, destroy
        return lambda *a: self.calls.append(name)


class FakeWebview:
    def __init__(self):
        self.window = FakeWindow()
        self.started = {}

    def create_window(self, title, url, **kw):
        self.title, self.url, self.kw = title, url, kw
        return self.window

    def start(self, func, **kw):
        self.started = kw
        func()  # the window "opens", then the user closes it at once


class FakeVoice:
    def __init__(self, message="Iris is listening."):
        self.running, self.message, self.stops = False, message, 0

    def start(self):
        self.running = self.message == "Iris is listening."
        return self.message

    def stop(self):
        self.stops += 1
        self.running = False


def test_app_run_serves_the_dashboard_in_a_window_and_cleans_up(monkeypatch):
    from iris import firstrun

    firstrun.mark_done()
    monkeypatch.setenv("IRIS_DASHBOARD_PORT", "0")
    wv, voice = FakeWebview(), FakeVoice()
    started = []

    def start():
        started.append(1)
        return "Iris is listening."

    monkeypatch.setattr(voice, "start", start)
    a = app.App(wv, forms=fake_forms(), voice=cast(app.VoiceLoop, voice))
    assert a.run() == 0
    assert wv.title == "Iris" and wv.url.startswith("http://127.0.0.1:") and wv.url.endswith("/") and wv.url == a.url
    assert wv.kw["hidden"] is False
    assert wv.started["private_mode"] is False and wv.started["icon"].endswith("iris.ico")
    assert started == [1] and voice.stops >= 1  # started on open, stopped on the way out
    assert app.ICON.exists()


def test_first_run_opens_the_setup_tab_and_waits_to_listen(monkeypatch):
    monkeypatch.setenv("IRIS_DASHBOARD_PORT", "0")
    wv, voice = FakeWebview(), FakeVoice()

    def start():
        pytest.fail("no listening before setup is finished")

    monkeypatch.setattr(voice, "start", start)
    a = app.App(wv, voice=cast(app.VoiceLoop, voice))
    a.run()
    assert wv.url.endswith("/#setup")


def test_the_app_tells_about_a_newer_release_through_the_tray(monkeypatch):
    from iris import update

    monkeypatch.setattr(update, "_fetch", lambda: {"tag_name": "v99.0.0", "html_url": "u"})
    a = app.App(FakeWebview(), forms=fake_forms(), voice=cast(app.VoiceLoop, FakeVoice()), listen=False)
    tray = a.tray
    assert tray is not None  # forms were passed, so the app has a tray icon
    tray.start()
    monkeypatch.setattr(tray, "start", lambda: None)  # _started must not start a second tray thread
    a._started()
    assert wait_for(lambda: any("v99.0.0" in b for b in tray.icon.balloons))


def test_app_falls_back_to_a_free_port_and_starts_hidden_in_the_background(monkeypatch):
    from iris import dashboard

    taken = dashboard.make_server(port=0)
    try:
        monkeypatch.setenv("IRIS_DASHBOARD_PORT", str(taken.server_address[1]))
        wv = FakeWebview()
        app.App(wv, voice=cast(app.VoiceLoop, FakeVoice()), background=True, listen=False).run()
        assert not wv.url.endswith(f":{taken.server_address[1]}/")
        assert wv.kw["hidden"] is True
    finally:
        taken.server_close()


def test_app_tells_the_tray_when_listening_could_not_start(monkeypatch):
    message = "Voice mode is already running in a terminal."
    a = app.App(FakeWebview(), forms=fake_forms(), voice=cast(app.VoiceLoop, FakeVoice(message)))
    tray = a.tray
    assert tray is not None  # forms were passed, so the app has a tray icon
    tray.start()
    monkeypatch.setattr(tray, "start", lambda: None)  # _started must not start a second tray thread
    a._started()
    assert tray.icon.balloons == ["Voice mode is already running in a terminal."]


def test_closing_hides_to_the_tray_and_says_so_once():
    a = app.App(FakeWebview(), forms=fake_forms(), voice=cast(app.VoiceLoop, FakeVoice()))
    a.window = FakeWindow()
    tray = a.tray
    assert tray is not None  # forms were passed, so the app has a tray icon
    tray.start()
    assert a._on_closing() is False and a._on_closing() is False
    assert wait_for(lambda: a.window.calls.count("hide") == 2)
    assert len(tray.icon.balloons) == 1 and "keeps running" in tray.icon.balloons[0]
    a._quitting = True
    assert a._on_closing() is True


def test_closing_quits_when_the_tray_icon_failed_to_start(monkeypatch):
    forms = fake_forms()

    def no_shell():
        raise RuntimeError("no shell")

    monkeypatch.setattr(forms, "NotifyIcon", no_shell)
    a = app.App(FakeWebview(), forms=forms, voice=cast(app.VoiceLoop, FakeVoice()))
    a.window = FakeWindow()
    tray = a.tray
    assert tray is not None  # forms were passed, so the app has a tray icon
    monkeypatch.setattr(tray.ready, "wait", lambda timeout=None: False)  # the ten-second wait is over at once
    assert tray.start() is False and not tray.ready.is_set()
    assert a._on_closing() is True  # no icon to come back from: the close quits Iris instead of hiding it


def test_closing_quits_when_there_is_no_tray_at_all():
    a = app.App(FakeWebview(), voice=cast(app.VoiceLoop, FakeVoice()))
    a.window = FakeWindow()
    assert a.tray is None  # no forms in the tests, so there is no tray icon to come back from
    assert a._on_closing() is True


def test_tray_run_does_not_crash_when_the_icon_fails(monkeypatch):
    forms = fake_forms()

    def no_shell():
        raise RuntimeError("no shell")

    monkeypatch.setattr(forms, "NotifyIcon", no_shell)
    a = app.App(FakeWebview(), forms=forms, voice=cast(app.VoiceLoop, FakeVoice()))
    tray = a.tray
    assert tray is not None  # forms were passed, so the app has a tray icon
    tray._run()  # the failed icon is caught and printed, not raised into the tray thread


def test_open_restores_only_a_minimized_window():
    a = app.App(FakeWebview(), voice=cast(app.VoiceLoop, FakeVoice()))
    a.window = FakeWindow()
    a.open()
    assert a.window.calls == ["show"]
    a._minimized = True
    a.open()
    assert a.window.calls == ["show", "show", "restore"]


def test_settings_opens_the_settings_tab():
    a = app.App(FakeWebview(), voice=cast(app.VoiceLoop, FakeVoice()))
    a.window = FakeWindow()
    a.settings()
    assert a.window.calls == ["show", "evaluate_js"]


def test_restart_voice_stops_then_starts_and_is_offered_to_the_dashboard(monkeypatch):
    from iris import dashboard

    monkeypatch.setenv("IRIS_DASHBOARD_PORT", "0")
    voice = FakeVoice()
    a = app.App(FakeWebview(), voice=cast(app.VoiceLoop, voice), listen=False)
    seen = {}

    def start(func, **kw):
        seen["hook"] = dashboard.APP_HOOKS.get("restart_voice")

    a.webview.start = start
    a.run()
    assert seen["hook"] == a.restart_voice and "restart_voice" not in dashboard.APP_HOOKS
    assert a.restart_voice() == "Iris is listening." and voice.running and voice.stops == 2


def test_toggle_listening_and_quit():
    voice = FakeVoice()
    a = app.App(FakeWebview(), forms=fake_forms(), voice=cast(app.VoiceLoop, voice))
    a.window = FakeWindow()
    tray = a.tray
    assert tray is not None  # forms were passed, so the app has a tray icon
    tray.start()
    a.toggle_listening()
    assert voice.running and tray.icon.balloons[-1] == "Iris is listening."
    a.toggle_listening()
    assert not voice.running and "microphone is free" in tray.icon.balloons[-1]
    a._voice_exited(2, "last line")
    assert "exit code 2" in tray.icon.balloons[-1]
    a.quit()
    assert a.window.calls == ["destroy"] and voice.stops == 2
    a._voice_exited(0, "")  # after Quit: no balloon
    assert "exit code 0" not in a.tray.icon.balloons[-1]


def test_toggle_listening_without_a_tray_icon_still_starts_and_stops():
    voice = FakeVoice()
    a = app.App(FakeWebview(), voice=cast(app.VoiceLoop, voice))
    assert a.tray is None  # no forms were passed, so there is no icon to notify
    a.toggle_listening()
    assert voice.running and voice.stops == 0  # started; the message has nowhere to go, and that is fine
    a.toggle_listening()
    assert not voice.running and voice.stops == 1  # stopped silently: no balloon, but the microphone is free


def test_main_needs_pywebview(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "webview", None)
    assert app.main([]) == 1
    assert "pip install" in capsys.readouterr().err


def test_main_brings_the_running_app_forward(monkeypatch):
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace())
    monkeypatch.setattr(app, "take_mutex", lambda name: None)
    shown = []
    monkeypatch.setattr(app, "show_running", lambda: shown.append(True))
    assert app.main([]) == 0 and shown == [True]


def test_main_runs_the_app(monkeypatch):
    seen: dict[str, Any] = {}
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace())
    monkeypatch.setattr(app, "take_mutex", lambda name: 1)
    monkeypatch.setattr(app, "_set_app_id", lambda: seen.setdefault("app_id", True))
    monkeypatch.setattr(app, "winforms", lambda: "forms")

    class FakeApp:
        def __init__(self, webview, forms, background):
            seen.update(forms=forms, background=background)

        def run(self):
            return 0

    monkeypatch.setattr(app, "App", FakeApp)
    assert app.main(["--background"]) == 0
    assert seen == {"app_id": True, "forms": "forms", "background": True}


# --- started without a console (Iris.exe is pythonw) -----------------------------------------------------------------

def test_log_when_windowless_sends_output_to_app_log(monkeypatch):
    out, err = sys.stdout, sys.stderr
    assert app.log_when_windowless() is None  # a console (here: pytest's capture): nothing changes
    assert (sys.stdout, sys.stderr) == (out, err)
    path = app.log_dir() / "app.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x" * (app.LOG_MAX_BYTES + 1), encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert app.log_when_windowless() == path
    try:
        print("hello from pythonw")
        print("an error", file=sys.stderr)
        assert sys.stdout is sys.stderr
    finally:
        sys.stdout.close()
    assert path.read_text(encoding="utf-8") == "hello from pythonw\nan error\n"
    assert path.with_name("app.log.1").stat().st_size == app.LOG_MAX_BYTES + 1  # the big one moved aside


def test_log_when_windowless_appends_to_a_small_app_log_without_rotating(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    path = app.log_dir() / "app.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("old line\n", encoding="utf-8")  # small: below LOG_MAX_BYTES there is nothing to move aside
    assert app.log_when_windowless() == path
    try:
        print("new line")
    finally:
        sys.stdout.close()
    assert path.read_text(encoding="utf-8") == "old line\nnew line\n"  # appended, not rotated away
    assert not path.with_name("app.log.1").exists()


def test_main_logs_to_a_file_first(monkeypatch):
    calls = []
    monkeypatch.setattr(app, "log_when_windowless", lambda: calls.append("log"))
    monkeypatch.setitem(sys.modules, "webview", None)  # not installed: main says so and stops
    assert app.main([]) == 1
    assert calls == ["log"]


def test_main_shares_a_hidden_console_when_windowless(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(app, "log_when_windowless", lambda: tmp_path / "app.log")
    monkeypatch.setattr(app, "share_hidden_console", lambda: calls.append("console"))
    monkeypatch.setitem(sys.modules, "webview", None)
    assert app.main([]) == 1
    assert calls == ["console"]
