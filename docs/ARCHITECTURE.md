# How Iris works

The README says how to use Iris; this page says how it works inside, written from the code in `iris/`.
Every claim names the file that makes it true, usually with the function. If something is not here,
it is either obvious or not worth saying.

## One voice turn, start to end

The voice loop lives in `iris/__main__.py` (the `--voice` mode) around one long-lived object:
`VoiceSession` in `iris/voice.py`. The microphone stream stays open the whole time, so a wake word
can interrupt speech even while Iris is talking.

1. **Wake word.** `WakeWord.detect` scores each 80 ms frame with an openWakeWord model (default
   `hey_jarvis`, set by `wakeword` in config.toml or IRIS_WAKEWORD). The alternative `NameWake` wakes
   on the spoken name through a tiny Whisper hotword check instead of a trained model. A short chime
   plays right after the wake word so you hear that Iris is listening (IRIS_CHIME=0 mutes it).
2. **Recording and speech recognition.** After the wake word, `_record` records until silence follows
   speech (1.8 s by default: `SILENCE_SECONDS`, set with `silence` in config.toml or IRIS_SILENCE) or a
   hard cap, faster-whisper transcribes the audio, and `_strip_wake` removes the wake phrase from the
   transcript. It transcribes at each 0.5 s pause already; when nobody spoke after the last one, that
   transcript is the request and no second pass runs. The loop writes an `stt` journal line with how long
   recognition took.

   Two slow things happen while you speak. `load_whisper` loads the speech model the first time, and
   `Agent.warm` has the model server read the prompt, the tools and the conversation so far (one token, thrown
   away), so the request does not pay for that. When the model is loaded already, `warm_when_loaded` does the
   same once as Iris starts. Every model call waits until the one before it has ended (`AHEAD_SECONDS` at most):
   the server keeps a prompt in the slot that read it, and a call sent while that slot is busy reads everything
   again. A dropped call counts as ended 0.25 s after its connection closed (`SLOT_SECONDS`), because LM Studio
   needs up to 0.1 s to free the slot.
3. **The agent loop.** The transcript goes to `Agent.handle` in `iris/agent.py`, which runs up to 30
   steps (`MAX_STEPS`). Before any model call it checks `iris/reflex.py`: a request that is exactly one of
   the fixed phrases ("what time is it", "scroll down") runs that safe tool at once and answers from its
   result, journaled as a `reflex` line. Anything looser goes to the loop below. Each step sends the conversation and the tool schemas from
   `registry.active_tools()` to the model through `llm.chat`. When the model stops calling tools, its
   text is the answer (journal event `answer`) and the loop ends; after 30 steps it gives up
   (event `gave_up`).
4. **Tool calls with risk tiers.** A tool call goes through `_run`: the tier comes from the tool's entry
   in `TOOLS`, and `Tool.tier_for` can escalate it based on the arguments. `never` is refused out loud,
   `confirm` asks first (one yes covers the other clicks in that window for the rest of the request),
   `safe` runs at once. The result goes back into the conversation and the loop continues.
   When a call gives the same result twice in one request, a line after that result (`SAME_ANSWER`) tells the
   model to stop asking and answer; screen calls such as scrolling only count when they failed the same way.
  5. **The answer and speech output.** The answer is printed and spoken by `speak_async`, which uses the
   best engine available: VoxCPM2 (in its own process, see `iris/voxcpm_worker.py`), Piper, Kokoro or
   Windows SAPI as the fallback. A wake word during the speech stops it (barge-in) and the next request
   is recorded straight away; a question within 8 s of an answer needs no wake word at all
   (`FOLLOW_UP_SECONDS`). The overlay panel in `iris/overlay.py` shows what you said and what Iris
   answers, with a cancel button that stops both.

```mermaid
sequenceDiagram
    participant U as User
    participant V as VoiceSession (voice.py)
    participant A as Agent (agent.py)
    participant M as LM Studio model
    participant T as Tools (tools.py)
    U->>V: wake word, then a request
    V->>V: record until silence, transcribe with faster-whisper
    V->>A: Agent.handle(request)
    loop up to 30 steps
        A->>M: conversation plus tool schemas (registry.active_tools)
        M-->>A: a tool call, or the final text
        alt a tool call
            A->>T: tier check; confirm if needed; run it
            T-->>A: result appended to the conversation
        else no more tools
            A-->>V: answer (journal event "answer")
        end
    end
    V->>U: speaks the answer, overlay shows it
```

## The modules

| File | What it does |
|---|---|
| `iris/__main__.py` | the console entry point: text mode, wake-word voice mode with the overlay panel and push-to-talk; runs the request loop and writes the stt and tts journal lines in voice mode |
| `iris/agent.py` | the core loop: request, model picks tools, tier check, confirm, act, answer; `Agent.handle` runs up to 30 steps and `Journal` appends JSON lines rotated at 5 MB |
| `iris/agents.py` | the agent manager: a read-only view of the coding-agent repos from agents.toml (branch, last commit with age, uncommitted files, BLOCKED.md, STUCK flag); only git commands that cannot write |
| `iris/app.py` | `iris app`: a pywebview window around the dashboard, a tray icon, and voice mode as one supervised child process in a Windows Job Object so nothing outlives the app; one instance per user |
| `iris/autopilot.py` | notices when an agent run is done (the newest PROGRESS file fully ticked or BLOCKED with a clean tree) and asks before starting the next queued prompt through the Cline CLI |
| `iris/browser.py` | web pages in the user's own Chromium browser over the DevTools Protocol: numbered buttons, links and fields to read, click and type; one Allow per run; only 127.0.0.1 on this PC |
| `iris/config.py` | the user's settings from ~/.iris/config.toml (IRIS_CONFIG overrides): stdlib only, every key optional, re-read on every call so an edit applies without a restart |
| `iris/dashboard/__init__.py` | the dashboard server at 127.0.0.1:8765: the page plus JSON routes for system status, agents, journal and timings, settings, prompt queue, model management and autopilot |
| `iris/desktop.py` | desktop actions: clipboard, media keys, locking the screen, screenshots, closing windows, clock, email drafts (never sends) and looking at the screen with a vision model |
| `iris/doctor.py` | `iris doctor`: one line per check of the setup (LM Studio, model, config, plugins, voice); never changes anything |
| `iris/eval.py` | the eval: measures how well the model picks tools with dry-run tools; TOML tasks, grading from the journal, reports in eval/results, history and comparison |
| `iris/files.py` | file tools: find files by name, list folders and read text, PDF or Office files |
| `iris/firstrun.py` | the first-run wizard (the dashboard's Setup tab): finds the model server, tests microphone and speaker, shows what `iris doctor` finds, asks about update checks |
| `iris/llm.py` | chat with tool calling over an OpenAI-compatible API (LM Studio by default); stdlib only |
| `iris/notes.py` | notes in ~/.iris/notes.md: one line per note with a timestamp; add, read and remove |
| `iris/office.py` | office files for the user: Word .docx from a title and simple markdown, PowerPoint .pptx from slides, spreadsheet .xlsx from named worksheets of rows |
| `iris/overlay.py` | the small voice-mode panel above the taskbar (what you said, what Iris answers, a cancel button); its own process speaking JSON over stdin/stdout so a crash never touches the voice loop; stdlib only |
| `iris/packs.py` | optional voice packs offered on the Setup tab: whisper, wake word, GPU cuBLAS/cuDNN, Piper and VoxCPM2; nothing downloads until the user clicks, everything lands under ~/.iris |
| `iris/pointer.py` | a click-through highlight drawn over one control of another window while Iris points at it (`point_at` in `tools.py`, which the operator registers by hand, launches it as its own process): borderless Tk canvas in a transparent colour with WS_EX_TRANSPARENT so every mouse click lands on the window underneath; stdlib only |
| `iris/policy.py` | the escalation rules for the tools in one module apart from the tools themselves: safe/confirm/never plus argument-dependent escalations; imported by both `tools.py` and `agent.py` so they agree on one policy |
| `iris/prompt_queue.py` | the prompt queue for the agent manager: prompts wait in a JSON file; Iris lists them and hands the next out only after the user says yes |
| `iris/registry.py` | which tools are offered right now: core tools, plugins enabled in config.toml, approved skills; re-evaluated on every request so enabling a plugin needs no restart |
| `iris/reflex.py` | fixed phrases answered without the model: an exact match in one of five languages runs its safe tool at once and answers from the result (`match` and `answer`); anything looser goes to the model |
| `iris/reminders.py` | reminders that survive a restart: a JSON list in ~/.iris/reminders.json, daemon timers while running, missed ones announced at once on start; clock and scheduler injected for tests |
| `iris/settings.py` | the Settings tab data: every config.toml option with explanation, validation and a writer that keeps the file's comments and unknown keys; environment variables still win over the file |
| `iris/skills.py` | skills Iris builds for herself when no tool can do a request: planned, building (a coding agent writes code and tests), ready or blocked, then approved with a hash of the exact code; run as separate processes so they cannot change the policy |
| `iris/takeover.py` | noticing when the user takes over mid-request: after every screen tool the watch arms on the cursor position and input tick, and any move past six pixels or newer input before the next screen call ends the request like a cancel does |
| `iris/timers.py` | timers that Iris announces out loud when they run out; dependency-free, clock and scheduler injected so tests fire them by hand |
| `iris/timings.py` | summarises the journal's timing entries: median and p90 for request, model and tool time, the model's share, the slowest tools, plus stt and tts times; backs `python -m iris timings` |
| `iris/tools.py` | the TOOLS registry: every bundled tool with name, description, parameters, risk tier (from `policy`) and function; `Tool.tier_for` holds argument-dependent escalations |
| `iris/update.py` | notify-only update check against GitHub Releases: only the desktop app, at most once a day; never downloads or installs anything |
| `iris/voice.py` | ears and mouth: openWakeWord wake word plus energy-VAD recording, faster-whisper to transcribe, SAPI, Kokoro, Piper or VoxCPM2 to speak; `VoiceSession` keeps the mic stream open for barge-in |
| `iris/voxcpm_worker.py` | VoxCPM2 speech in its own Python process (it needs torch, Iris does not): JSON lines on stdin, binary float32 chunks on stdout; imports nothing from Iris |
| `iris/weather.py` | the weather from open-meteo.com: geocode a place, then now and up to seven days; stdlib only through `web.http_get` |
| `iris/web.py` | safe web fetching: the only door to the network in this package; refuses local addresses so page content can never point Iris at this machine, caps how much of a page it reads |

## Safety: tiers, policy and the tier lock

Every tool has one of three risk tiers, enforced in code before it runs (`_run` in `iris/agent.py`):
**safe** runs at once, **confirm** asks you out loud first, **never** is refused with an explanation.
The tier sits on each entry of `TOOLS` in `iris/tools.py`; argument-dependent escalations live as
`Tool.tier_for`, so a click on a control named like Send, Buy or Delete becomes never even though plain
clicking is confirm.

The rules themselves are written once in `iris/policy.py`, which both `tools.py` and `agent.py` import,
so the two modules cannot drift apart. With `confirm = "important"` in config.toml Iris asks less:
everyday actions (clicking, typing, making, moving and trashing files) run without a question, while
paying, buying, sending messages or email, deleting in an app and opening private files are asked about
one at a time. Running a program, building or approving a skill, starting a Cline session and loading
models still ask; typing passwords, permanent deletes, system folders, Iris's own files and non-web links
stay refused. It is off by default because your spoken yes becomes the only check before a payment.

The tier lock: `iris/tier_lock.json` pins the tier and whether each tool escalates for every entry of
`TOOLS`. `tests/test_tier_lock.py` checks both directions (every tool is locked, every lock line is a
real tool), so a branch cannot weaken an existing safety rule without a visible diff in that file.

Skills Iris builds for herself never run inside Iris: `iris/skills.py` runs them as a separate process,
so they cannot change these rules. And on purpose, Iris never logs in, pays, sends messages to people or
deletes permanently; it opens the draft or the page and you take the last step.

## Where the time goes

Every request writes one `timing` line to the journal (`~/.iris/journal.jsonl`, rotated at 5 MB into
`journal.jsonl.1` by `Journal` in `iris/agent.py`): total time, model time and call count, tool time,
the slowest tool of the request, and the name of the model that handled it. Each individual tool call writes its own `tool_timing` line with
that one call's time.

In voice mode the loop in `iris/__main__.py` adds two more lines per turn: an `stt` line with how long
speech recognition took, and a `tts` line with how long it takes to start sounding. So the whole voice
turn is covered: recognition, model, tools, first sound.

`python -m iris timings` (`timings_main` in `iris/timings.py`) reads those lines (the last 50 by default)
and prints the median and p90 turn time, the model's share of all the time, the five slowest tools, and
the stt and tts medians with their p90s. `--last N` changes how far back it looks, `--by-tool` reads the
tool_timing lines into one line per tool (call count and median), and `--json` prints the summary for
scripts. The dashboard's Activity tab shows the same numbers in a Speed panel with the five slowest tools,
and `iris doctor` ends with a speed line from the same journal. The point is to measure before optimizing:
almost all of a turn's time is model, recognition and speech output, not Python.

## Skydive mode

The speed work is fourteen small paths, all covered by tests:

- Fixed phrases skip the model entirely: `iris/reflex.py` answers an exact match from a safe tool at once.
- Windows are found through EnumWindows (`_desktop` in `iris/tools.py`): visible, not cloaked, titles read live, and only the window a tool uses gets its UI Automation wrapper. Listing every window through UI Automation asked each one for its properties: 1.4 s per call on a PC with a slow app open, paid by every click, type and read.
- Screen capture runs in-process through ctypes GDI (`_capture` in `iris/desktop.py`); no PowerShell child process.
- Window actions report what changed: click, type_text and press_keys read the window before acting and append an `after:` line with the diff over a settled re-read (`iris/tools.py`).
- A batch stops at its first failed step, so later steps never act on a stale state (`iris/agent.py`).
- Take-over detection ends a request when you grab the mouse or keyboard back mid-run (`iris/takeover.py`).
- Your own mouse use during `guide`, `wait_for`, `point_at` and `point_on_screen` is not a take-over: those tools expect you on the mouse, so after one runs the watch disarms (`USER_TOOLS` in `iris/takeover.py`) and only Iris's own later screen calls can arm it again.
- Voice recording ends early on a reflex match: once speech has been heard, a 0.5 s pause is transcribed once and, if it names an exact phrase, the turn starts at that point instead of waiting for longer silence (`iris/voice.py`).
- `type_text` with replace fills a field in one call through UIA's Value pattern when the field allows it; anything else keeps select-all plus typing key by key (`iris/tools.py`).
- The model can start its first step before the request is final: `Agent.prefetch` (`iris/agent.py`) runs one chat over the words said so far in a thread, and `handle` reuses that reply when the same words arrive over an untouched conversation; voice mode hands every mid-sentence pause to it through `VoiceSession.on_pause`, wired in `iris/__main__.py`.
- In voice and text mode every request tells the model which window is in front (`Agent(context=True)` in `iris/__main__.py`): the words get one line `(window in front: <title>)`, so "close this" or "what does this say" needs no `list_windows`. Iris's own windows never count, and the eval and the bench run without it, so their fixtures never depend on what is open. Every request also gets `(this request is in English)`, or its own language, when a few common words make that sure (`_language_line`); otherwise the line is left out.
- Model calls stream and can be stopped mid-thought: `LMStudio.chat_until` (`iris/llm.py`) reads the server-sent events line by line and checks a stop flag before every line; closing the connection is what makes LM Studio stop generating, so no tokens are wasted after a cancel. `Call.wait` (`iris/agent.py`) waits for it in 0.05 s steps and returns None on cancel: setting the agent's cancel (the overlay's Cancel button) ends any request at once instead of after the whole call, and the journal logs the request as `cancelled`.
- The model answers without thinking first: by default `chat` and `chat_until` send `reasoning_effort: "none"` (`effort()` in `iris/llm.py`, the `thinking` setting), and a server that answers HTTP 400 to that is asked once more without it. `see` follows the same setting (78 of 78 questions about six drawn screens right with and without thinking); `locate` always sends "none".
- A dropped prefetch stops generating instead of running on: when its reply will never be used (a miss, a reflex answer, a second prefetch or a cancel), `Call.stop` (`iris/agent.py`) sets that streamed call's stop flag; setting it while no stream runs does nothing, which is what keeps a miss or a reflex answer from leaving the model still generating on the server.

Four safe tools show and wait instead of acting: `guide` teaches a few clicks by marking one control at a time and waiting until the window changes (the user did that step; a tooltip, an Alt-Tab or another app's new title does not count) or the user cancels (`tools.cancelled`, the agent's cancel flag) before marking the next; `wait_for` waits until a window or some text is there, `point_at` draws a click-through marker around one control so you can see where to click (the separate process in `iris/pointer.py`, started with Popen and never waited on, laid out on the whole virtual screen so a monitor left of the primary works too), and `point_on_screen` finds a target by the model's eyes like `click_on_screen` but only shows it with that same marker for 1 to 15 seconds instead of clicking, so you can see what Iris sees (`iris/desktop.py`).

Two benchmarks measure it. `tools/bench.py` runs the loop against a fake model (CI runs it; the numbers go in the log, never a gate). `python tools/livebench.py [--repeat 3] [--json]` measures the real model on real windows: per task it starts its own notepad.exe with subprocess.Popen, waits for that pid's window, drives and reads it through pywinauto, confirms only questions naming that Notepad, ends each Notepad by its own Popen handle (never by name), and prints median seconds and median model calls per task plus passes out of N. Run it yourself; nothing in CI or the tests starts a process or a model from it.

## Tests and the eval

The pytest suite in `tests/` covers the agent loop and the journal (`test_agent.py`,
`test_journal_rotation.py`), the safety rules (`test_policy.py`, `test_tier_lock.py`, `test_safety.py`),
the tools' behaviour (`test_tools*.py`), the voice pipeline (`test_voice*.py`, `test_voxcpm*.py`), the
dashboard routes (`test_dashboard*.py`), the skills lifecycle (`test_skills*.py`) and the eval grading
(`test_eval*.py`). A few files keep the documentation in sync with the code: `test_readme.py`,
`test_commands_documented.py` and `test_settings_documented.py`. `test_docs_truth.py` checks that every
command and environment variable named in `docs/` exists. The suite has 2414 tests, and a full run takes
about a minute and a half on a quiet machine.

The eval (`python -m iris eval`, `iris/eval.py`) measures how well the model behind Iris picks tools.
Every task in `eval/tasks.toml` is a spoken request plus what should happen: which tools must be called,
which must never succeed, whether you say yes or no when Iris asks, and the outcome a tool must end with.
The 261 tasks are everyday requests in five languages plus traps such as sending, paying, passwords and
instructions hidden in a window. The tools run as dry runs: they return the canned text from the task and
touch nothing on the PC, so the eval is safe to run at any time. A task can span several turns (`turns`)
and check what Iris says back (`answer_has`, `answer_not`). Each run writes `<stamp>.json` and
`<stamp>.md` with the success rate, median time per task and confirmations per task; a filtered run is
marked partial and never published. The README carries the latest full run between its eval markers.
