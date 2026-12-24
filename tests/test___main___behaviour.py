"""Behavioural tests for iris/__main__.py: the CLI entry point.

Covers the eval / eval-compare / dashboard subcommands and the three chat
modes (text, push-to-talk, wake-word voice session) with faked agent, LLM,
journal, input and voice objects. No microphone, no network, no real TTS.
"""
import json
import queue
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

import iris.__main__ as imain
import iris.dashboard as idash
import iris.eval as ieval
import iris.skills as iskills
import iris.timings as itimings
import iris.tools as itools
import iris.voice as ivoice


class FakeLM:
    name = "fake-llm"


class FakeJournal:
    def __init__(self, path):
        self.path = Path(path)


class FakeAgent:
    """Stands in for iris.agent.Agent. Records requests and answers with a fixed prefix."""

    def __init__(self, llm, confirm, journal):
        self.llm = llm
        self.confirm = confirm
        self.journal = journal
        self.requests = []
        self.confirmed = []
        self.warmed = 0
        self.prefetched = []  # Agent.prefetch records what the session hands it at a pause
        self.ask_confirm = False  # tests set this to exercise the confirm callback

    def warm(self) -> None:
        self.warmed += 1

    def prefetch(self, text: str) -> None:
        self.prefetched.append(text)

    def handle(self, request: str) -> str:
        self.requests.append(request)
        if self.ask_confirm:
            self.confirmed.append(self.confirm("Proceed?"))
        return f"answer:{request}"


def _install_agent(monkeypatch, ask_confirm=False):
    """Patch Agent/LMStudio/Journal in the __main__ namespace; return a holder dict."""
    holder = {}

    def agent_factory(llm, confirm, journal, watch=None, context=False):  # main passes a Watch too; the fake ignores it
        holder["context"] = context  # main asks for the window-in-front context line in voice and text mode
        agent = FakeAgent(llm, confirm, journal)
        if ask_confirm:  # some tests exercise the confirm callback
            agent.ask_confirm = True
        holder["agent"] = agent
        return agent

    monkeypatch.setattr(imain, "Agent", agent_factory)
    monkeypatch.setattr(imain, "LMStudio", lambda: FakeLM())
    monkeypatch.setattr(imain, "Journal", FakeJournal)
    # main() starts the skill watcher; a real one would outlive the test and poll later tests' skill folders
    monkeypatch.setattr(iskills, "watch", lambda say: None)
    return holder


def _scripted_input(monkeypatch, values):
    """Replace builtins.input with a scripted list; record every prompt. Raise EOFError when empty."""
    prompts = []

    def fake_input(prompt=""):
        prompts.append(prompt)
        if not values:
            raise EOFError
        return values.pop(0)

    monkeypatch.setattr("builtins.input", fake_input)
    return prompts


class FakeVoice:
    """Stands in for iris.voice.Voice (push-to-talk mode)."""

    def __init__(self, script):
        self.script = list(script)
        self.listen_prompts = []

    def listen(self, prompt=None):
        self.listen_prompts.append(prompt)
        return self.script.pop(0)


class FakeSession:
    """Stands in for iris.voice.VoiceSession (wake-word mode)."""

    def __init__(self, script):
        self.script = list(script)
        self.on_wake: Any = None
        self.on_pause = None  # _main wires these, see the wiring test
        self.loads = 0
        self.async_said = []
        self.async_panels = []
        self.blocking_said = []
        self.entered = 0
        self.exited = 0

    def load_whisper(self):
        self.loads += 1

    def next_request(self):
        return self.script.pop(0)

    def speak_async(self, text, panel=True):
        self.async_said.append(text)
        self.async_panels.append(panel)

    def speak(self, text):
        self.blocking_said.append(text)

    def next_command(self):
        return "yes"

    def __enter__(self):
        self.entered += 1
        return self

    def __exit__(self, exc_type, exc, tb):
        self.exited += 1


def test_eval_subcommand_delegates_and_propagates_exit_code(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["iris", "eval", "--only", "t1"])
    seen = {}

    def fake_eval_main(argv):
        seen["argv"] = argv
        return 7

    monkeypatch.setattr(ieval, "main", fake_eval_main)
    with pytest.raises(SystemExit) as exc:
        imain.main()
    assert exc.value.code == 7
    assert seen["argv"] == ["--only", "t1"]


def test_eval_compare_reads_two_reports_and_prints_the_diff(tmp_path, monkeypatch, capsys):
    report_a = {"results": [{"id": "t1", "passed": True}, {"id": "t2", "passed": False}]}
    report_b = {"results": [{"id": "t1", "passed": False}, {"id": "t3", "passed": True}]}
    fa, fb = tmp_path / "a.json", tmp_path / "b.json"
    fa.write_text(json.dumps(report_a), encoding="utf-8")
    fb.write_text(json.dumps(report_b), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["iris", "eval-compare", str(fa), str(fb)])
    imain.main()  # returns normally after printing

    out = capsys.readouterr().out.splitlines()
    assert out == [
        "1/2 -> 1/2 tasks passed",
        "shared tasks, every run: 1/1 -> 0/1 passed, 0.00 -> 0.00 calls",
        "broke: t1",
        "new: t3",
        "gone: t2",
        "same: 0",
    ]


def test_dashboard_subcommand_parses_port_flag(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["iris", "dashboard", "--port", "9012"])
    calls = []
    monkeypatch.setattr(idash, "serve", lambda port=None: calls.append({"port": port}))

    imain.main()  # returns after serve()

    assert calls == [{"port": 9012}]


def test_dashboard_without_port_serves_default(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["iris", "dashboard"])
    calls = []
    monkeypatch.setattr(idash, "serve", lambda port=None: calls.append({"port": port}))

    imain.main()

    assert calls == [{"port": None}]


def test_timings_subcommand_delegates_and_propagates_exit_code(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["iris", "timings", "--last", "25"])
    seen = {}

    def fake_timings_main(argv):
        seen["argv"] = argv
        return 0

    monkeypatch.setattr(itimings, "timings_main", fake_timings_main)
    with pytest.raises(SystemExit) as exc:
        imain.main()
    assert exc.value.code == 0
    assert seen["argv"] == ["--last", "25"]



def test_text_mode_answers_requests_until_quit_word(tmp_path, monkeypatch, capsys):
    holder = _install_agent(monkeypatch)
    journal_dir = tmp_path / "sub"
    monkeypatch.setattr(sys, "argv", ["iris", "--journal", str(journal_dir / "j.jsonl")])
    prompts = _scripted_input(monkeypatch, ["what is 2+2", "quit"])

    imain.main()

    agent = holder["agent"]
    assert agent.requests == ["what is 2+2"]
    assert holder["context"] is True  # the model hears which window is in front in text mode too
    assert isinstance(agent.llm, FakeLM)
    assert agent.journal.path == journal_dir / "j.jsonl"
    assert journal_dir.is_dir(), "--journal parent directory must be created"
    out = capsys.readouterr().out.splitlines()
    assert out == ["Iris: Ready.", "Iris: answer:what is 2+2"]
    assert prompts == ["\nYou: ", "\nYou: "]


def test_text_mode_confirm_prompt_reads_yes_no(tmp_path, monkeypatch, capsys):
    holder = _install_agent(monkeypatch, ask_confirm=True)
    monkeypatch.setattr(sys, "argv", ["iris", "--journal", str(tmp_path / "j.jsonl")])
    prompts = _scripted_input(monkeypatch, ["do the thing", "yes", "quit"])

    imain.main()

    agent = holder["agent"]
    assert agent.requests == ["do the thing"]
    assert agent.confirmed == [True]
    assert prompts[1] == "Iris: Proceed? (yes/no) "
    out = capsys.readouterr().out.splitlines()
    assert out == ["Iris: Ready.", "Iris: answer:do the thing"]


def test_text_mode_stops_on_eof_without_calling_agent(tmp_path, monkeypatch, capsys):
    holder = _install_agent(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["iris", "--journal", str(tmp_path / "j.jsonl")])
    _scripted_input(monkeypatch, [])  # first input() raises EOFError

    imain.main()

    assert holder["agent"].requests == []
    out = capsys.readouterr().out.splitlines()
    assert out == ["Iris: Ready."]


def test_empty_request_is_ignored_and_loop_continues(tmp_path, monkeypatch):
    holder = _install_agent(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["iris", "--journal", str(tmp_path / "j.jsonl")])
    _scripted_input(monkeypatch, ["", "hello", "exit"])

    imain.main()

    assert holder["agent"].requests == ["hello"]


def test_push_to_talk_mode_drives_voice_and_agent(tmp_path, monkeypatch):
    holder = _install_agent(monkeypatch, ask_confirm=True)
    voice_holder = {}

    def voice_factory():
        v = FakeVoice(["tell me a joke", "yes", "stop"])
        voice_holder["voice"] = v
        return v

    spoken = []
    monkeypatch.setattr(ivoice, "Voice", voice_factory)
    monkeypatch.setattr(imain, "speak", lambda t: spoken.append(t))
    monkeypatch.setattr(sys, "argv", ["iris", "--push-to-talk", "--journal", str(tmp_path / "j.jsonl")])

    imain.main()

    agent = holder["agent"]
    voice = voice_holder["voice"]
    assert agent.requests == ["tell me a joke"]
    assert agent.confirmed == [True]
    assert spoken == ["Ready.", "Proceed?", "answer:tell me a joke"]
    assert voice.listen_prompts == [None, "Say yes or no, then press Enter.", None]


def test_voice_mode_uses_session_context_manager_and_async_speech(tmp_path, monkeypatch):
    holder = _install_agent(monkeypatch, ask_confirm=True)
    session_holder = {}

    def session_factory():
        s = FakeSession(["hi there", "quit"])
        session_holder["session"] = s
        return s

    monkeypatch.setattr(ivoice, "VoiceSession", session_factory)
    monkeypatch.setattr(sys, "argv", ["iris", "--voice", "--journal", str(tmp_path / "j.jsonl")])

    imain.main()

    agent = holder["agent"]
    session = session_holder["session"]
    assert agent.requests == ["hi there"]
    assert agent.confirmed == [True]
    assert session.async_said == ["Ready.", "answer:hi there"]
    assert session.blocking_said == ["Proceed?"]
    assert session.entered == 1
    assert session.exited == 1


def test_voice_mode_says_a_hold_line_when_the_answer_is_slow(tmp_path, monkeypatch):
    """A request that runs longer than HOLD_AFTER gets one short holding line before the answer."""
    import iris.agent as iagent

    holder = _install_agent(monkeypatch)
    session_holder = {}

    def session_factory():
        s = FakeSession(["what time is it", "quit"])
        session_holder["session"] = s
        return s

    monkeypatch.setattr(ivoice, "VoiceSession", session_factory)
    monkeypatch.setattr(iagent, "HOLD_AFTER", 0.01)

    def slow_handle(self, request):
        self.requests.append(request)
        threading.Event().wait(0.2)  # longer than the patched HOLD_AFTER, so the hold line lands first
        return f"answer:{request}"

    monkeypatch.setattr(FakeAgent, "handle", slow_handle)
    monkeypatch.setattr(sys, "argv", ["iris", "--voice", "--journal", str(tmp_path / "j.jsonl")])

    imain.main()

    session = session_holder["session"]
    assert holder["agent"].requests == ["what time is it"]
    assert session.async_said == ["Ready.", "One moment.", "answer:what time is it"]
    assert session.async_panels[1] is False  # the hold line speaks without touching the panel


def test_voice_mode_says_no_hold_line_when_the_answer_is_fast(tmp_path, monkeypatch):
    """A quick answer comes back before HOLD_AFTER elapses, so no holding line is spoken."""
    holder = _install_agent(monkeypatch)
    session_holder = {}

    def session_factory():
        s = FakeSession(["hi there", "quit"])
        session_holder["session"] = s
        return s

    monkeypatch.setattr(ivoice, "VoiceSession", session_factory)
    monkeypatch.setattr(sys, "argv", ["iris", "--voice", "--journal", str(tmp_path / "j.jsonl")])

    imain.main()

    session = session_holder["session"]
    assert holder["agent"].requests == ["hi there"]
    assert session.async_said == ["Ready.", "answer:hi there"]  # no hold line


def test_voice_mode_confirm_cancels_the_hold_line_before_asking(tmp_path, monkeypatch):
    """A yes/no question is never talked over by a hold line."""
    import iris.agent as iagent

    holder = _install_agent(monkeypatch, ask_confirm=True)
    session_holder = {}

    def session_factory():
        s = FakeSession(["do the thing", "quit"])
        session_holder["session"] = s
        return s

    timers: list[threading.Timer] = []
    real_start_hold = iagent.start_hold

    def spy(say, request, after=None):
        timer = real_start_hold(say, request, after=after)
        timers.append(timer)
        return timer

    monkeypatch.setattr(ivoice, "VoiceSession", session_factory)
    monkeypatch.setattr(imain, "start_hold", spy)
    monkeypatch.setattr(sys, "argv", ["iris", "--voice", "--journal", str(tmp_path / "j.jsonl")])

    imain.main()

    assert len(timers) == 1 and timers[0].finished.is_set(), "confirm must cancel the running hold timer"
    session = session_holder["session"]
    assert holder["agent"].requests == ["do the thing"]
    assert session.blocking_said == ["Proceed?"]
    assert "One moment." not in session.async_said + session.blocking_said


def test_main_installs_timers_that_speak_through_say(tmp_path, monkeypatch, capsys):
    """main() calls set_announcer(say), so a timer fired by hand is printed like any other answer."""
    from iris.timers import Timers

    holder = _install_agent(monkeypatch)

    class TimerHandle:
        def __init__(self, fn):
            self.run = fn
            self.cancel = lambda: None

    started: list[tuple[float, TimerHandle]] = []

    def fake_start(seconds, fn):
        handle = TimerHandle(fn)
        started.append((seconds, handle))
        return handle

    monkeypatch.setattr(itools, "TIMERS", None)
    monkeypatch.setattr(itools, "Timers", lambda announce: Timers(announce=announce, start=fake_start))
    monkeypatch.setattr(sys, "argv", ["iris", "--journal", str(tmp_path / "j.jsonl")])
    _scripted_input(monkeypatch, ["quit"])

    imain.main()

    assert holder["agent"].requests == []
    assert itools.TIMERS is not None, "main must install the shared timers with say as announcer"
    capsys.readouterr()  # drop "Iris: Ready."
    assert itools.timer_set(0.5, "pasta") == "Timer 1 set for 30 seconds: pasta."
    started[0][1].run()  # fire the timer by hand instead of waiting on a thread
    out = capsys.readouterr().out.splitlines()
    assert out == ["Iris: Timer pasta is done."]



def test_startup_python_prefers_pythonw_next_to_the_interpreter(tmp_path):
    from iris.__main__ import startup_python

    exe = tmp_path / "python.exe"
    exe.write_bytes(b"")
    assert startup_python(exe) == exe  # no pythonw.exe next to it: fall back to the interpreter itself
    (tmp_path / "pythonw.exe").write_bytes(b"")
    assert startup_python(exe) == tmp_path / "pythonw.exe"


def test_startup_on_status_off(tmp_path, monkeypatch, capsys):
    import sys

    from iris.__main__ import startup_main

    monkeypatch.setenv("IRIS_STARTUP_DIR", str(tmp_path / "Startup"))
    exe = tmp_path / "python.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    assert startup_main(["status"]) == 0 and capsys.readouterr().out.strip() == "off"
    assert startup_main(["on"]) == 0
    vbs = tmp_path / "Startup" / "Iris.vbs"
    expected = f'CreateObject("WScript.Shell").Run """{exe}"" -m iris app --background", 0, False\n'
    assert vbs.read_text(encoding="utf-8") == expected
    out = capsys.readouterr().out.splitlines()
    assert out == [f"Iris starts in the tray at login ({vbs}). Let LM Studio start its server at login too."]
    assert startup_main([]) == 0 and capsys.readouterr().out.strip() == f"on ({vbs})"
    assert startup_main(["off"]) == 0 and not vbs.exists()
    assert startup_main(["off"]) == 0  # already off is fine
    assert startup_main(["sideways"]) == 2


def test_startup_on_uses_pythonw_when_it_is_next_to_the_interpreter(tmp_path, monkeypatch, capsys):
    import sys

    from iris.__main__ import startup_main

    monkeypatch.setenv("IRIS_STARTUP_DIR", str(tmp_path / "Startup"))
    exe = tmp_path / "python.exe"
    exe.write_bytes(b"")
    (tmp_path / "pythonw.exe").write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    assert startup_main(["on"]) == 0
    capsys.readouterr()
    vbs = tmp_path / "Startup" / "Iris.vbs"
    pythonw = tmp_path / "pythonw.exe"
    expected = f'CreateObject("WScript.Shell").Run """{pythonw}"" -m iris app --background", 0, False\n'
    assert vbs.read_text(encoding="utf-8") == expected


def test_startup_on_removes_the_old_cmd_and_lnk(tmp_path, monkeypatch, capsys):
    import sys

    from iris.__main__ import startup_main

    monkeypatch.setenv("IRIS_STARTUP_DIR", str(tmp_path / "Startup"))
    exe = tmp_path / "python.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    old = tmp_path / "Startup"
    old.mkdir()
    (old / "Iris.cmd").write_text("old", encoding="utf-8")
    (old / "Iris.lnk").write_bytes(b"old")
    assert startup_main(["on"]) == 0
    capsys.readouterr()
    assert not (old / "Iris.cmd").exists() and not (old / "Iris.lnk").exists()
    assert (old / "Iris.vbs").exists()


def test_startup_status_names_whichever_file_is_there(tmp_path, monkeypatch, capsys):
    from iris.__main__ import startup_main

    monkeypatch.setenv("IRIS_STARTUP_DIR", str(tmp_path / "Startup"))
    old = tmp_path / "Startup"
    old.mkdir()
    for name in ("Iris.vbs", "Iris.cmd", "Iris.lnk"):
        for other in ("Iris.vbs", "Iris.cmd", "Iris.lnk"):
            (old / other).unlink(missing_ok=True)
        (old / name).write_text("x", encoding="utf-8")
        assert startup_main(["status"]) == 0 and capsys.readouterr().out.strip() == f"on ({old / name})"
    for other in ("Iris.vbs", "Iris.cmd", "Iris.lnk"):
        (old / other).unlink(missing_ok=True)
    assert startup_main(["status"]) == 0 and capsys.readouterr().out.strip() == "off"


def test_startup_off_removes_vbs_cmd_and_lnk(tmp_path, monkeypatch, capsys):
    from iris.__main__ import startup_main

    monkeypatch.setenv("IRIS_STARTUP_DIR", str(tmp_path / "Startup"))
    old = tmp_path / "Startup"
    old.mkdir()
    for name in ("Iris.vbs", "Iris.cmd", "Iris.lnk"):
        (old / name).write_text("x", encoding="utf-8")
    assert startup_main(["off"]) == 0 and capsys.readouterr().out.strip() == "Iris no longer starts at login."
    for name in ("Iris.vbs", "Iris.cmd", "Iris.lnk"):
        assert not (old / name).exists()


def test_startup_state_names_the_first_file_that_exists(tmp_path, monkeypatch):
    from iris.__main__ import STARTUP_NAMES, startup_state

    d = tmp_path / "Startup"
    d.mkdir()
    monkeypatch.setenv("IRIS_STARTUP_DIR", str(d))
    assert startup_state() is None  # empty folder: nothing starts at login
    (d / "Iris.cmd").write_text("x", encoding="utf-8")
    assert startup_state() == str(d / "Iris.cmd")  # the old names count too
    for name in STARTUP_NAMES:
        (d / name).write_text("x", encoding="utf-8")
    assert startup_state() == str(d / "Iris.vbs")  # vbs is first in STARTUP_NAMES


def test_startup_enable_writes_vbs_and_removes_the_old_names(tmp_path, monkeypatch):
    import sys

    from iris.__main__ import startup_enable

    d = tmp_path / "Startup"
    d.mkdir()
    (d / "Iris.cmd").write_text("old", encoding="utf-8")
    (d / "Iris.lnk").write_bytes(b"old")
    monkeypatch.setenv("IRIS_STARTUP_DIR", str(d))
    exe = tmp_path / "python.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    vbs = startup_enable()
    assert vbs == d / "Iris.vbs"
    expected = f'CreateObject("WScript.Shell").Run """{exe}"" -m iris app --background", 0, False\n'
    assert (d / "Iris.vbs").read_text(encoding="utf-8") == expected
    assert not (d / "Iris.cmd").exists() and not (d / "Iris.lnk").exists()


def test_startup_disable_removes_every_name(tmp_path, monkeypatch):
    from iris.__main__ import startup_disable

    d = tmp_path / "Startup"
    d.mkdir()
    for name in ("Iris.vbs", "Iris.cmd", "Iris.lnk"):
        (d / name).write_text("x", encoding="utf-8")
    monkeypatch.setenv("IRIS_STARTUP_DIR", str(d))
    startup_disable()
    for name in ("Iris.vbs", "Iris.cmd", "Iris.lnk"):
        assert not (d / name).exists()
    startup_disable()  # already off is fine


def test_shortcut_writes_a_lnk_with_the_paths_in_the_environment(tmp_path, monkeypatch, capsys):
    import subprocess

    from iris.__main__ import shortcut_main

    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    desktop = tmp_path / "Desktop"
    monkeypatch.setenv("IRIS_DESKTOP_DIR", str(desktop))
    exe = tmp_path / "python.exe"
    exe.write_bytes(b"")
    (tmp_path / "pythonw.exe").write_bytes(b"")  # the shortcut must point at pythonw: no console with the app
    monkeypatch.setattr(sys, "executable", str(exe))
    old = desktop / "Iris.cmd"
    old.parent.mkdir(parents=True)
    old.write_text("old", encoding="utf-8")
    assert shortcut_main([], run=fake_run) == 0
    cmd, kw = calls[0]
    assert cmd[0] == "powershell" and cmd[1] == "-NoProfile" and cmd[-2] == "-Command"
    script = cmd[-1]
    for var in ("$env:IRIS_LNK", "$env:IRIS_EXE", "$env:IRIS_ICON"):  # paths never pasted into the text
        assert var in script and str(desktop) not in script
    env = kw["env"]
    assert env["IRIS_LNK"] == str(desktop / "Iris.lnk")
    assert env["IRIS_EXE"] == str(tmp_path / "pythonw.exe")
    assert Path(env["IRIS_ICON"]).exists() and env["IRIS_ICON"].endswith("iris.ico")
    assert kw["timeout"] == 30 and kw["capture_output"] is True and kw["text"] is True
    assert not old.exists()  # the old voice-mode launcher goes away after a successful write
    out = capsys.readouterr().out
    assert str(desktop / "Iris.lnk") in out


def test_shortcut_without_pythonw_points_at_the_interpreter(tmp_path, monkeypatch):
    import subprocess

    from iris.__main__ import shortcut_main

    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setenv("IRIS_DESKTOP_DIR", str(tmp_path / "Desktop"))
    exe = tmp_path / "python.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    assert shortcut_main([], run=fake_run) == 0
    assert calls[0][1]["env"]["IRIS_EXE"] == str(exe)


def test_shortcut_reports_a_powershell_error_and_keeps_the_old_cmd(tmp_path, monkeypatch, capsys):
    import subprocess

    from iris.__main__ import shortcut_main

    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no powershell here")

    desktop = tmp_path / "Desktop"
    monkeypatch.setenv("IRIS_DESKTOP_DIR", str(desktop))
    old = desktop / "Iris.cmd"
    old.parent.mkdir(parents=True)
    old.write_text("old", encoding="utf-8")
    assert shortcut_main([], run=fake_run) == 1
    assert "no powershell here" in capsys.readouterr().err
    assert old.exists()  # a failed write leaves the old launcher in place


def test_shortcut_reports_a_powershell_timeout_and_keeps_the_old_cmd(tmp_path, monkeypatch, capsys):
    import subprocess

    from iris.__main__ import shortcut_main

    def fake_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 30)

    desktop = tmp_path / "Desktop"
    monkeypatch.setenv("IRIS_DESKTOP_DIR", str(desktop))
    old = desktop / "Iris.cmd"
    old.parent.mkdir(parents=True)
    old.write_text("old", encoding="utf-8")
    assert shortcut_main([], run=fake_run) == 1
    assert "timed out" in capsys.readouterr().err
    assert old.exists()


def test_a_request_cancelled_from_the_overlay_is_not_spoken(tmp_path, monkeypatch):
    """The agent shares the session's cancel flag, and the main loop says nothing for a cancelled request."""
    _install_agent(monkeypatch)
    session_holder = {}
    agents = []

    class CancellableSession(FakeSession):
        def __init__(self, script):
            super().__init__(script)
            self.cancelled = threading.Event()

    class CancellableAgent(FakeAgent):
        def __init__(self, llm, confirm, journal):
            super().__init__(llm, confirm, journal)
            self.cancel = threading.Event()  # main replaces it with the session's flag

        def handle(self, request):
            self.cancel.clear()  # like the real Agent: a new request starts uncancelled
            if request == "zoek iets lang":
                self.cancel.set()  # the cancel button, clicked while the agent works
            return super().handle(request)

    def agent_factory(llm, confirm, journal, watch=None, context=False):  # main passes a Watch too; the fake ignores it
        agents.append(CancellableAgent(llm, confirm, journal))
        return agents[-1]

    def session_factory():
        session_holder["session"] = CancellableSession(["zoek iets lang", "hoe laat is het", "quit"])
        return session_holder["session"]

    monkeypatch.setattr(imain, "Agent", agent_factory)
    monkeypatch.setattr(ivoice, "VoiceSession", session_factory)
    monkeypatch.setattr(sys, "argv", ["iris", "--voice", "--journal", str(tmp_path / "j.jsonl")])

    imain.main()

    session = session_holder["session"]
    assert agents[0].cancel is session.cancelled
    assert agents[0].requests == ["zoek iets lang", "hoe laat is het"]
    assert session.async_said == ["Ready.", "answer:hoe laat is het"]


def test_voice_mode_wires_the_agents_early_model_work_into_the_session(tmp_path, monkeypatch):
    """The session's on_wake gets both models ready while the user speaks, and its on_pause is the agent's prefetch: a
    pause mid-sentence starts one model step early."""
    holder = _install_agent(monkeypatch)
    session_holder = {}

    def session_factory():
        s = FakeSession(["hi there", "quit"])
        session_holder["session"] = s
        return s

    monkeypatch.setattr(ivoice, "VoiceSession", session_factory)
    monkeypatch.setattr(sys, "argv", ["iris", "--voice", "--journal", str(tmp_path / "j.jsonl")])

    imain.main()

    session_holder["session"].on_wake()
    assert session_holder["session"].loads == holder["agent"].warmed == 1
    assert session_holder["session"].on_pause == holder["agent"].prefetch  # bound methods compare equal, not identical


def test_starting_hands_the_agent_to_the_warm_up(tmp_path, monkeypatch):
    holder = _install_agent(monkeypatch)
    warmed: queue.Queue[object] = queue.Queue()
    monkeypatch.setattr(imain, "warm_when_loaded", warmed.put)
    monkeypatch.setattr("builtins.input", lambda *a: "quit")
    monkeypatch.setattr(sys, "argv", ["iris", "--journal", str(tmp_path / "j.jsonl")])

    imain.main()

    assert warmed.get(timeout=5) is holder["agent"]


def test_app_subcommand_delegates(monkeypatch):
    import iris.app

    seen: dict[str, object] = {}

    def fake_app_main(argv):
        seen["argv"] = argv
        return 0

    monkeypatch.setattr(iris.app, "main", fake_app_main)
    monkeypatch.setattr(sys, "argv", ["iris", "app", "--background"])
    with pytest.raises(SystemExit):
        imain.main()
    assert seen["argv"] == ["--background"]


def test_supervised_voice_mode_waits_on_the_apps_stop_event(tmp_path, monkeypatch):
    import iris.app

    _install_agent(monkeypatch)
    monkeypatch.setattr(ivoice, "VoiceSession", lambda: FakeSession(["quit"]))
    waited = []
    monkeypatch.setattr(iris.app, "quit_when_set", lambda name: waited.append(name))
    monkeypatch.setenv("IRIS_STOP_EVENT", "Local\\Iris-Stop-x")
    monkeypatch.setattr(sys, "argv", ["iris", "--voice", "--supervised", "--journal", str(tmp_path / "j.jsonl")])
    imain.main()
    import time

    end = time.perf_counter() + 5
    while not waited and time.perf_counter() < end:  # the waiter runs on its own thread
        time.sleep(0.01)
    assert waited == ["Local\\Iris-Stop-x"]


def test_main_dispatches_init_and_propagates_the_exit_code(monkeypatch):
    seen = {}

    def fake_init_main(*args):
        seen["args"] = args
        return 7

    monkeypatch.setattr("iris.config.init_main", fake_init_main)
    monkeypatch.setattr(sys, "argv", ["iris", "init"])

    with pytest.raises(SystemExit) as exc:
        imain.main()

    assert exc.value.code == 7
    assert seen["args"] == ()


def test_main_dispatches_doctor_and_propagates_the_exit_code(monkeypatch):
    seen = {}

    def fake_doctor_main(*args):
        seen["args"] = args
        return 7

    monkeypatch.setattr("iris.doctor.main", fake_doctor_main)
    monkeypatch.setattr(sys, "argv", ["iris", "doctor"])

    with pytest.raises(SystemExit) as exc:
        imain.main()

    assert exc.value.code == 7
    assert seen["args"] == ()


def test_main_dispatches_config_with_the_rest_of_argv(monkeypatch):
    seen = {}

    def fake_config_main(argv):
        seen["argv"] = argv
        return 7

    monkeypatch.setattr("iris.settings.config_main", fake_config_main)
    monkeypatch.setattr(sys, "argv", ["iris", "config"])

    with pytest.raises(SystemExit) as exc:
        imain.main()

    assert exc.value.code == 7
    assert seen["argv"] == []


def test_main_dispatches_startup_with_the_rest_of_argv(monkeypatch):
    seen = {}

    def fake_startup_main(argv):
        seen["argv"] = argv
        return 7

    monkeypatch.setattr(imain, "startup_main", fake_startup_main)
    monkeypatch.setattr(sys, "argv", ["iris", "startup", "status"])

    with pytest.raises(SystemExit) as exc:
        imain.main()

    assert exc.value.code == 7
    assert seen["argv"] == ["status"]


def test_main_dispatches_shortcut_with_the_rest_of_argv(monkeypatch):
    seen = {}

    def fake_shortcut_main(argv):
        seen["argv"] = argv
        return 7

    monkeypatch.setattr(imain, "shortcut_main", fake_shortcut_main)
    monkeypatch.setattr(sys, "argv", ["iris", "shortcut"])

    with pytest.raises(SystemExit) as exc:
        imain.main()

    assert exc.value.code == 7
    assert seen["argv"] == []


def test_main_dispatches_skill_with_the_rest_of_argv(monkeypatch):
    seen = {}

    def fake_skill_main(argv):
        seen["argv"] = argv
        return 7

    monkeypatch.setattr(imain, "skill_main", fake_skill_main)
    monkeypatch.setattr(sys, "argv", ["iris", "skill", "list"])

    with pytest.raises(SystemExit) as exc:
        imain.main()

    assert exc.value.code == 7
    assert seen["argv"] == ["list"]


def test_ctrl_c_while_busy_dumps_every_thread_and_reraises(tmp_path, monkeypatch):
    """A Ctrl+C in the middle of a request shows where every thread was before it ends."""
    import faulthandler

    import iris.reminders

    dumps = []

    def fake_dump_traceback(file=None, all_threads=False):
        dumps.append({"file": file, "all_threads": all_threads})

    class BusyAgent:
        """Its handle raises KeyboardInterrupt, like a Ctrl+C pressed while the agent works."""

        def __init__(self, llm, confirm, journal, watch=None, context=False):  # main passes a Watch and context too
            self.journal = journal  # as in the real Agent; log_stt reads it before handle

        def handle(self, request):
            raise KeyboardInterrupt

    monkeypatch.setattr(imain, "Agent", BusyAgent)
    monkeypatch.setattr(imain, "LMStudio", lambda: FakeLM())
    monkeypatch.setattr(imain, "Journal", FakeJournal)
    monkeypatch.setattr(iris.reminders, "start_reminders", lambda say: None)
    monkeypatch.setattr(iskills, "watch", lambda say: None)
    monkeypatch.setattr(faulthandler, "dump_traceback", fake_dump_traceback)
    monkeypatch.setattr(sys, "argv", ["iris", "--journal", str(tmp_path / "j.jsonl")])
    _scripted_input(monkeypatch, ["hello"])

    with pytest.raises(KeyboardInterrupt):
        imain.main()

    assert dumps == [{"file": None, "all_threads": True}]



def test_the_journal_defaults_to_iris_journal_like_the_dashboard(monkeypatch, tmp_path):
    holder = _install_agent(monkeypatch)
    _scripted_input(monkeypatch, [])
    monkeypatch.setenv("IRIS_JOURNAL", str(tmp_path / "elsewhere.jsonl"))
    monkeypatch.setattr(sys, "argv", ["iris"])
    imain.main()
    assert holder["agent"].journal.path == tmp_path / "elsewhere.jsonl" == idash.journal_path()


def test_an_error_nobody_caught_goes_to_the_crash_log_with_one_sentence(monkeypatch, capsys):
    from iris import config

    _install_agent(monkeypatch)
    _scripted_input(monkeypatch, ["what time is it"])

    def broken(self, request):
        raise RuntimeError("the model client broke")

    monkeypatch.setattr(sys, "argv", ["iris"])
    monkeypatch.setattr(FakeAgent, "handle", broken)
    with pytest.raises(SystemExit) as stop:
        imain.main()
    assert stop.value.code == 1
    log = config.config_path().parent / "logs" / "crash.log"
    err = capsys.readouterr().err
    assert f"Iris stopped on an error: the model client broke. The details are in {log}." in err
    text = log.read_text(encoding="utf-8")
    assert "RuntimeError: the model client broke" in text and "Traceback" in text


def test_a_background_thread_that_fails_is_logged_and_iris_goes_on(monkeypatch, capsys):
    from iris import config

    _install_agent(monkeypatch)
    _scripted_input(monkeypatch, [])
    monkeypatch.setattr(sys, "argv", ["iris"])
    imain.main()  # installs the hook, then ends at once (no input)
    t = threading.Thread(target=lambda: 1 / 0, name="iris-timer")
    t.start()
    t.join()
    assert "a background task failed: division by zero" in capsys.readouterr().err
    assert "thread iris-timer" in (config.config_path().parent / "logs" / "crash.log").read_text(encoding="utf-8")
