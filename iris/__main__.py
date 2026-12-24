"""python -m iris              type requests
python -m iris --voice         wake word mode: say "hey jarvis" (IRIS_WAKEWORD), stop on silence, hear answers
python -m iris --push-to-talk  old voice mode: press Enter to stop recording
python -m iris dashboard       read-only status page at http://127.0.0.1:8765 (add --port N if taken)
python -m iris app             the desktop app: the dashboard in a window, a tray icon, voice mode supervised
                               (pip install -e .[app]; --background starts in the tray only)
python -m iris autopilot       wait for a run in --repo to finish, then ask before starting the next queued prompt
python -m iris timings         how long recent requests took: median and p90, model share, slowest tools (--last N)
python -m iris init            write a starter ~/.iris/config.toml (asks your name and city)
python -m iris doctor          check the setup (LM Studio, model, config, plugins, voice) and say what to fix
python -m iris eval            run the eval tasks against the model (--repeat N, --only ID, --category NAME;
                               eval publish puts the latest score in the README, eval history shows the trend)
python -m iris eval-compare A B  what changed between two eval reports (eval/results/*.json)
python -m iris config          print every setting, its value and where it comes from (file, default, environment)
python -m iris startup on      start the tray app at login, with no console (off, status)
python -m iris shortcut        put an Iris.lnk on the desktop that starts the app with a double-click
python -m iris skill list      the skills Iris built; `skill export NAME` zips an approved one to share,
                               `skill import FILE [--tier safe]` adds a shared one for review (confirm by default)"""

from __future__ import annotations

import argparse
import contextlib
import os
import subprocess
import sys
import threading
import zipfile
from collections.abc import Callable
from functools import partial
from pathlib import Path

from iris import __version__, skills, tools
from iris.agent import Agent, Journal, start_hold
from iris.llm import LMStudio, effective_model
from iris.voice import is_yes, speak


def startup_dir() -> Path:
    """The user's Startup folder (IRIS_STARTUP_DIR overrides it for tests)."""
    return Path(os.environ.get("IRIS_STARTUP_DIR")
                or Path(os.environ.get("APPDATA", Path.home())) / "Microsoft/Windows/Start Menu/Programs/Startup")


def startup_python(exe: Path) -> Path:
    """The interpreter for the login script: pythonw.exe next to exe when it exists (no console), else exe."""
    pythonw = exe.with_name("pythonw.exe")
    return pythonw if pythonw.exists() else exe


# The files `iris startup on` may leave in the Startup folder; doctor reports which one is there.
STARTUP_NAMES = ("Iris.vbs", "Iris.cmd", "Iris.lnk")

# The desktop file `iris shortcut` writes; doctor reports whether it is there.
SHORTCUT_NAME = "Iris.lnk"


def startup_state() -> str | None:
    """The path of the first STARTUP_NAMES file in the Startup folder, or None when none is there."""
    d = startup_dir()
    for name in STARTUP_NAMES:
        if (d / name).exists():
            return str(d / name)
    return None


def startup_enable() -> Path:
    """Write Iris.vbs to the Startup folder, remove the old names it replaces, and return its path."""
    vbs = startup_dir() / "Iris.vbs"
    vbs.parent.mkdir(parents=True, exist_ok=True)
    exe = startup_python(Path(sys.executable))
    line = f'CreateObject("WScript.Shell").Run """{exe}"" -m iris app --background", 0, False\n'
    vbs.write_text(line, encoding="utf-8")
    for name in STARTUP_NAMES[1:]:
        (startup_dir() / name).unlink(missing_ok=True)
    return vbs


def startup_disable() -> None:
    """Remove every file `iris startup on` may have left in the Startup folder."""
    d = startup_dir()
    for name in STARTUP_NAMES:
        (d / name).unlink(missing_ok=True)


def startup_main(argv: list[str]) -> int:
    """`iris startup on|off|status`: start the tray app at login, with no console window."""
    what = argv[0] if argv else "status"
    if what == "on":
        vbs = startup_enable()
        print(f"Iris starts in the tray at login ({vbs}). Let LM Studio start its server at login too.")
    elif what == "off":
        startup_disable()
        print("Iris no longer starts at login.")
    elif what == "status":
        state = startup_state()
        if state is not None:
            print(f"on ({state})")
        else:
            print("off")
    else:
        print("usage: iris startup on|off|status", file=sys.stderr)
        return 2
    return 0


def desktop_dir() -> Path:
    """The user's real desktop folder (OneDrive may have moved it); IRIS_DESKTOP_DIR overrides it (tests)."""
    if os.environ.get("IRIS_DESKTOP_DIR"):
        return Path(os.environ["IRIS_DESKTOP_DIR"])
    import ctypes

    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)  # DESKTOPDIRECTORY
    return Path(buf.value or Path.home() / "Desktop")


def shortcut_main(argv: list[str], run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> int:
    """`iris shortcut`: an Iris.lnk on the desktop that starts the app (no console, its own icon); a second start
    just brings the running window forward."""
    lnk = desktop_dir() / SHORTCUT_NAME
    lnk.parent.mkdir(parents=True, exist_ok=True)
    exe = startup_python(Path(sys.executable))  # pythonw when it is there: no console with the app either
    icon = Path(__file__).parent / "assets" / "iris.ico"
    # the paths go in through the environment (Windows passes it as Unicode), never into the script text
    script = ("$w = New-Object -ComObject WScript.Shell; $s = $w.CreateShortcut($env:IRIS_LNK); "
              "$s.TargetPath = $env:IRIS_EXE; $s.Arguments = '-m iris app'; "
              "$s.IconLocation = $env:IRIS_ICON; $s.Description = 'Iris'; $s.Save()")
    env = {**os.environ, "IRIS_LNK": str(lnk), "IRIS_EXE": str(exe), "IRIS_ICON": str(icon)}
    try:
        r = run(["powershell", "-NoProfile", "-Command", script], env=env, capture_output=True, text=True,
                timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        print("could not write the shortcut: powershell timed out", file=sys.stderr)
        return 1
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr)
        return 1
    (desktop_dir() / "Iris.cmd").unlink(missing_ok=True)  # the old voice-mode launcher is replaced by this one
    print(f"Double-click {lnk} to start Iris. Delete it to remove the shortcut.")
    return 0


def skill_main(argv: list[str]) -> int:
    """`iris skill`: list the built skills, zip one to share or import a shared one for review."""
    ap = argparse.ArgumentParser(prog="iris skill")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    ex = sub.add_parser("export")
    ex.add_argument("name")
    ex.add_argument("--out", type=Path)
    im = sub.add_parser("import")
    im.add_argument("file", type=Path)
    im.add_argument("--tier", choices=["safe", "confirm"], default="confirm")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "list":
            print(skills.listing())
        elif a.cmd == "export":
            print(f"wrote {skills.export_skill(a.name, a.out)}")
        else:
            from iris.tools import TOOLS

            r = skills.import_skill(a.file, a.tier, set(TOOLS))
            print(f"imported {r['name']}: {r['status']}" + (f" ({'; '.join(r['problems'])})" if r["problems"] else ""))
            if r["status"] == "ready":
                print("Read its code on the dashboard's Skills tab, then approve it there or ask Iris to approve it.")
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def main() -> None:
    """Run Iris. An error nobody caught goes to logs/crash.log with its traceback, and the user gets one sentence
    that says where; an error in a background thread (a timer, a watcher) is logged the same way and voice mode
    carries on."""
    from iris import config

    def thread_failed(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None and not isinstance(args.exc_value, SystemExit):
            path = config.log_crash(f"thread {args.thread.name if args.thread else '?'}", args.exc_value)
            print(f"(a background task failed: {args.exc_value}; the details are in {path})", file=sys.stderr)

    threading.excepthook = thread_failed
    try:
        _main()
    except Exception as exc:  # the last stop: write it down, say where, exit non-zero
        path = config.log_crash("iris " + " ".join(sys.argv[1:]), exc)
        print(f"Iris stopped on an error: {exc}. The details are in {path}.", file=sys.stderr)
        raise SystemExit(1) from None


def log_stt(journal: Journal, session: object) -> None:
    """The speech-recognition time of the turn just heard (stt event), so a timing summary can show it; text mode
    has no session and logs nothing."""
    ms = getattr(session, "last_stt_ms", None)
    if isinstance(ms, int):
        journal.log(event="stt", ms=ms)


def log_tts(journal: Journal, ms: int | None) -> None:
    """The time from an answer being ready until its first sound (a tts event); nothing when the speaker never
    reported one."""
    if isinstance(ms, int):
        journal.log(event="tts", ms=ms)


def warm_when_loaded(agent: Agent) -> None:
    """Have the model read Iris's prompt at the start, so the first request does not wait for it. Only when LM Studio
    says the model is loaded already: any request would load it, and starting Iris must not fill the GPU."""
    from iris.dashboard import lmstudio_payload

    with contextlib.suppress(Exception):  # a head start only; the first request reports what is wrong
        models = lmstudio_payload().get("models", [])
        if any(m["id"] == effective_model() and m["state"] == "loaded" for m in models):
            agent.warm()


def _main() -> None:
    """Dispatch a subcommand such as dashboard or doctor; without one, run the request loop in text, push-to-talk
    or wake-word mode."""
    if len(sys.argv) > 1 and sys.argv[1] == "eval":
        from iris.eval import main as eval_main

        raise SystemExit(eval_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "eval-compare":
        import json as _json

        from iris.eval import compare

        a = _json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        b = _json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
        for line in compare(a, b):
            print(line)
        return
    if len(sys.argv) > 1 and sys.argv[1] == "dashboard":
        from iris.dashboard import serve

        port = None
        args = sys.argv[2:]
        for i, a in enumerate(args):
            if a == "--port" and i + 1 < len(args):
                port = int(args[i + 1])
        serve(port=port)
        return
    if len(sys.argv) > 1 and sys.argv[1] == "app":
        from iris.app import main as app_main

        raise SystemExit(app_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "init":
        from iris.config import init_main

        raise SystemExit(init_main())
    if len(sys.argv) > 1 and sys.argv[1] == "doctor":
        from iris.doctor import main as doctor_main

        raise SystemExit(doctor_main())
    if len(sys.argv) > 1 and sys.argv[1] == "config":
        from iris.settings import config_main

        raise SystemExit(config_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "startup":
        raise SystemExit(startup_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "shortcut":
        raise SystemExit(shortcut_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "skill":
        raise SystemExit(skill_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "autopilot":
        from iris.autopilot import autopilot_main

        raise SystemExit(autopilot_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "timings":
        from iris.timings import timings_main

        raise SystemExit(timings_main(sys.argv[2:]))
    ap = argparse.ArgumentParser(prog="iris", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--version", action="version", version=f"iris {__version__}")
    ap.add_argument("--voice", action="store_true")
    ap.add_argument("--push-to-talk", action="store_true")
    ap.add_argument("--journal", default=None)  # resolved after parsing: importing iris.dashboard loads http.server
    ap.add_argument("--supervised", action="store_true", help=argparse.SUPPRESS)  # started by `iris app`
    a = ap.parse_args()
    if a.journal is None:  # the default lives in iris.dashboard, imported only when it is needed
        from iris.dashboard import journal_path

        a.journal = str(journal_path())
    Path(a.journal).parent.mkdir(parents=True, exist_ok=True)
    if a.voice:
        from iris.app import VOICE_MUTEX, quit_when_set, take_mutex

        voice_mutex = take_mutex(VOICE_MUTEX)  # noqa: F841 - held until exit, so the app sees voice mode is running
        if a.supervised:  # the app sets this event to stop us cleanly
            threading.Thread(target=quit_when_set, args=(os.environ.get("IRIS_STOP_EVENT", ""),),
                             name="iris-supervised", daemon=True).start()

    session = None
    hold_timer: list[threading.Timer | None] = [None]  # the running hold-line timer, shared by the loop and confirm
    hear: Callable[[], str]
    say: Callable[[str], bool | threading.Thread | None]  # the three modes return different things; none is used
    if not (a.voice or a.push_to_talk):
        hear = lambda: input("\nYou: ")  # noqa: E731
        say = lambda t: print(f"Iris: {t}")  # noqa: E731

        def confirm(question: str) -> bool:
            return is_yes(input(f"Iris: {question} (yes/no) "))
    elif a.push_to_talk:
        from iris.voice import Voice

        v = Voice()
        hear = v.listen
        say = speak

        def confirm(question: str) -> bool:
            speak(question)
            return is_yes(v.listen("Say yes or no, then press Enter."))
    else:
        from iris.voice import VoiceSession

        session = VoiceSession()
        hear = session.next_request
        say = session.speak_async  # non-blocking: Iris talks while the next request is processed

        def confirm(question: str) -> bool:
            timer = hold_timer[0]
            if timer is not None:  # a hold line never talks over a yes/no question
                timer.cancel()
                hold_timer[0] = None
            session.speak(question)
            return is_yes(session.next_command())

    tools.set_announcer(say)  # timers speak through the same say as everything else
    from iris import reminders

    reminders.start_reminders(say)  # pending reminders wait on daemon threads and speak through the same say
    skills.watch(say)  # says when a skill the coding agent built is checked and ready, or blocked
    if session is not None:
        from iris import browser

        browser.watch(say)  # the browser's Allow question comes now, once, not in the middle of a request

    from iris.takeover import Watch, cursor_pos, last_input_tick

    agent = Agent(LMStudio(), confirm, Journal(Path(a.journal)), watch=Watch(cursor_pos, last_input_tick), context=True)
    if session is not None:
        session.on_spoken = partial(log_tts, agent.journal)  # each answer's first-sound time goes to the journal
        def on_wake() -> None:  # both models get ready while the request is still being spoken
            session.load_whisper()
            agent.warm()

        session.on_wake = on_wake
        session.on_pause = agent.prefetch  # a pause mid-sentence starts one model step before the request is final
    cancelled = getattr(session, "cancelled", None)  # set by the overlay's cancel button, see VoiceSession.cancel
    if cancelled is not None:
        agent.cancel = cancelled  # one flag: the agent checks it before every model and tool call
    threading.Thread(target=warm_when_loaded, args=(agent,), daemon=True).start()
    try:
        if session is not None:
            session.__enter__()  # keep the mic open so a wake word can interrupt speech later
        say("Ready.")
        while True:
            try:
                request = hear().strip()
            except (EOFError, KeyboardInterrupt):
                break
            if request.lower() in {"quit", "exit", "stop", "stoppen"}:
                break
            if request:
                if session is not None:
                    hold_timer[0] = start_hold(partial(session.speak_async, panel=False), request)
                log_stt(agent.journal, session)  # where speech recognition spent its time; text mode has no session
                try:
                    answer = agent.handle(request)
                finally:
                    timer = hold_timer[0]
                    if timer is not None:  # the answer or an error came; no holding line needed
                        timer.cancel()
                        hold_timer[0] = None
                if cancelled is None or not cancelled.is_set():  # a cancelled request says nothing
                    say(answer)
    except KeyboardInterrupt:
        # stopped with Ctrl+C while busy: show where every thread was, so a hang can be found afterwards
        import faulthandler

        faulthandler.dump_traceback(all_threads=True)
        raise
    finally:
        if session is not None:
            session.__exit__(None, None, None)


if __name__ == "__main__":  # pragma: no cover
    main()
