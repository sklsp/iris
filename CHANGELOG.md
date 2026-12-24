# Changelog

## Unreleased

- Iris finds Windows' own apps by their name in any of her five languages: "Kladblok" is the window that English Windows calls Notepad, and "open de rekenmachine" opens Calculator. A document is found by its file name too when Windows hides the extension.
- `find_files` searches the nearest folders first and stops after 6 s instead of after 20,000 files and folders, so it no longer misses a file in Documents because an earlier folder was large.
- A web search no longer waits up to a minute each time for a browser question nobody answers: it asks for 20 s once and uses DuckDuckGo's own page for the next two minutes.
- The first web request after a start failed when nothing else had used the network yet ("no place called Rotterdam").
- Asking for ComfyUI's status takes half a second instead of two when it is not running.
- When a window is not open, the answer to the model lists what is open, so it does not have to ask.
- Iris transcribes a request once instead of twice when you do not go on after a pause: about 0.4 s faster on a GPU and 4 s on a PC without one.
- Bold and code marks in an answer are no longer read out loud.
- Speech recognition loads while you speak your first request instead of after it, which saves about 3 s once per start.
- When the model is already loaded in LM Studio, it reads its prompt as Iris starts, so even the first request is fast. Starting Iris never loads a model.
- The model reads its prompt and tool list while you are still speaking: Iris starts that at the wake word, so the first request after a start, a model load or midnight waits much less or not at all.
- When you go on talking after a pause, Iris waits until the model server has really dropped her early guess before she asks again. The new question could miss the cached prompt and then took about 8 s longer.
- When a tool gives Iris the same answer twice in one request, she stops asking and tells you where it stands, instead of checking until she runs out of steps.
- New setting `thinking` (`IRIS_THINKING`, and in the Settings tab): how long the model thinks before each step. `none` is the default; some models need `low` or more to pick the right tool.
- The eval answers two calls the way the real tools do: a click on "Opslaan" fails while the Bestand menu is closed, and `calc_vram` accepts `system_status`. Waiting for a window that never comes ends in the real error.
- "Herinner me om drie uur" is set for 15:00; Iris sometimes set it for three hours from now.
- Iris answers faster: it asks the model not to think before each step (`reasoning_effort: "none"`), also when it looks for a spot on the screen. A model server that does not know the field is asked again without it. Questions about what is on the screen take 2.5 s instead of 4.2.
- `python tools/locatebench.py` measures how often and how fast your model finds the right spot on three drawn screens, and how often it invents one.
- Iris tells the model which language a request is in when it is sure, so an English question over Dutch files or reminders gets an English answer.
- The eval accepts the right answers it used to fail: a multiplication through `calculate`, and the day of the week from the date in the prompt. `timer_at` now checks the clock time that was set, and a new task checks "in three hours".
- `python tools/livecheck.py` asks your real model server for the four things Iris leans on: chat and streamed tool calls, a continued history and a cancel that stops generation; one line per check, exit code 0 only when every check passes.
- Skydive: your own mouse use during `guide`, `wait_for`, `point_at` and `point_on_screen` no longer counts as a take-over: after those tools run the watch disarms (`USER_TOOLS` in `iris/takeover.py`), so only Iris's own later screen calls can trip it.
- Finding a window costs under a millisecond instead of up to 1.4 s: Iris lists windows through EnumWindows (visible, not cloaked) and makes the UI Automation wrapper only for the window a tool uses. Every click, type and read used to pay that listing, several times with the after: check.
- Skydive: a new safe tool `guide` teaches a task of a few clicks: it marks one control at a time with a short label and waits until you did that step (the window changes, or a window opens or closes) before marking the next; it never clicks itself, and the overlay's cancel button ends the wait.
- `python -m iris timings` reports the Skydive paths: fixed commands that ran without the model (with their median time) and how many early answers were reused. `iris eval-compare` adds a line over the tasks both reports share, every run and its tool calls.
- Skydive: in voice and text mode the model hears which window is in front (`(window in front: <title>)` after the request), so "close this" or "type here" needs no list_windows; Iris's own windows never count, a prefetch made with another window in front is not reused, and the eval and the bench run without it. `tools/livebench.py` gained two "this window" tasks.
- The eval gives the agent a fixed window in front, so the scroll reflex task no longer depends on what is open on the PC.
- Every request now writes a `timing` line to the journal with its total time, model time and tool time; `python -m iris timings` summarises them (median and p90 turn time, the model's share of all the time, the slowest tools).
- Voice mode logs how long speech recognition took for each request (`stt` lines in the journal), and `python -m iris timings` summarises those too.
- Voice mode also logs how long each answer takes to start sounding (`tts` lines in the journal); `python -m iris timings` and the dashboard's Speed panel show them, so the whole voice turn is covered: speech recognition, model, tools, first sound.
- The dashboard's Activity tab shows the same summary in a Speed panel, fed by `/api/timings`.
- `iris doctor` ends with a speed line from the journal (median turn time and model share), and `python -m iris timings --json` prints the summary as JSON for scripts and bug reports.
- Each tool call writes a `tool_timing` line to the journal, and `python -m iris timings --by-tool` summarises them per tool (call count and median time, slowest first).
- The dashboard's Speed panel also lists the five slowest tools from their `tool_timing` lines.
- The journal rotates at 5 MB into `journal.jsonl.1`, so the dashboard, `iris timings` and `iris doctor` read the recent part only.
- `python -m iris timings` can compare models and narrow the window: each timing line names its model, `--by-model` prints one line per model (request count, median turn time, share of all the time), `--since YYYY-MM-DD` keeps entries from a date on and `--model NAME` keeps one model's lines.
- docs/ARCHITECTURE.md explains how Iris works inside, written from the code (the voice turn, every module, the safety rules, where the time goes); the README links to it near the top.
- `test_docs_truth.py` checks that every command and environment variable named in `docs/` exists.
- The dashboard's Speed panel lists the models side by side (request count, median turn time and share of all the time) when more than one model handled the recent requests.
- The README split: Voice, Plugins in detail and Environment variables moved to docs/voice.md, docs/plugins.md and docs/environment.md; the README keeps a short summary of each section.
- You can ask Iris what it did today (`journal_today`); its answer now also includes the median answer time of the day from the journal's timing lines.
- mypy now runs in strict mode for every module except policy, registry, eval and skills.
- Every iris command starts faster: the modules that `iris --help` loads import urllib.request inside the functions that use it instead of at module level, so a cold start skips the whole chain (about 34 ms on Windows).
- `iris startup on` now starts the tray app at login through an `Iris.vbs` in your Startup folder (pythonw, hidden), with no console window; it removes any older Iris.cmd or Iris.lnk from there.
- `iris shortcut` now puts an `Iris.lnk` on your desktop that starts the app with its icon and no console; a second start just brings the running window forward, and any older Iris.cmd is removed.
- ruff now also checks the SIM, PIE, C4, RET and PERF rule sets on iris/ and tests/, and every finding was fixed without changing behaviour.
- ruff now also checks the PTH and RUF rule sets on iris/ and tests/, and every finding was fixed without changing behaviour; the protected files keep their per-file ignores for the new rules too.
- Tests are type-checked by mypy as well; 14 test modules still sit on the ignore list until they are typed.
- git, Cline CLI and lms output are decoded as UTF-8 with replacement, so the dashboard's agent status and autopilot survive any text on a non-UTF-8 locale code page.
- The dashboard's Settings tab has a "Start Iris in the tray at login" switch that writes or removes the Startup-folder entry (`/api/startup`); an installer build answers that it manages its own entry.
- When `agents.toml` names a nightshift command, the dashboard's Repos tab shows the active run above the repo list (done and blocked counts, current item and minutes on it, last gate check); `/api/agents` carries it as a `nightshift` key.
- The dashboard's nightshift line now starts with whether the supervisor is running or stopped and ends with how many minutes ago the run was last updated; older nightshift versions that report neither read as stopped with no age.
- Skydive: screen capture runs in-process through ctypes GDI (`_capture` in `iris/desktop.py`) instead of a PowerShell child process, so looking at the screen costs about one call, not a spawned shell.
- Skydive: exact fixed phrases are answered by reflexes without any model call (`iris/reflex.py`); only safe tools appear there and anything looser still goes to the model.
- Skydive: window actions (click, type_text, press_keys) report what changed with an `after:` line over a settled re-read of the window.
- Skydive: a batch of tool calls stops at its first failed step; later steps never run on a stale state.
- Skydive: take-over detection (`iris/takeover.py`) ends a request when you grab the mouse or keyboard back while Iris drives the screen.
- Skydive: `python tools/livebench.py [--repeat 3] [--json]` measures Iris on the real model against Notepad windows it starts and kills itself; docs/ARCHITECTURE.md gains a "Skydive mode" section next to where the time goes.
- Skydive: voice recording ends early on a reflex match; once speech has been heard, a 0.5 s pause is transcribed and an exact phrase starts the turn at once instead of waiting for longer silence (`SilenceDetector.silent_seconds` in `iris/voice.py`).
- Skydive: `type_text` with replace sets the text through UIA's Value pattern when the field allows it, so filling a field takes one call instead of select-all plus typing key by key.
- Skydive: `wait_for` waits until a window or some text is there; like the next entry it is a function in `iris/tools.py` that the operator registers as a tool by hand.
- Skydive: `point_at` draws a click-through marker around one control so you can see where to click; it never clicks, types or moves the mouse and runs as its own process (`iris/pointer.py`).
- Skydive: `Agent.prefetch` starts the model's first step over the words said so far while a request is still forming; a later call with the same words and an untouched conversation reuses that reply, and its timing line carries `prefetched: true` (`iris/agent.py`).
- Skydive: voice mode hands every mid-sentence pause to that prefetch through `VoiceSession.on_pause`, wired in `iris/__main__.py`; a reflex match still skips the model entirely.
- Skydive: `point_on_screen` finds a target with the vision model like `click_on_screen` but only shows it with the click-through marker for 1 to 15 seconds instead of clicking, so you can see what Iris sees (`iris/desktop.py`).
- Skydive: `tools/bench.py` measures one turn with and without a warm prefetch against its fake model, median of 10 runs each, and prints what the prefetched first step saves.
- Skydive: streamed model calls (`LMStudio.chat_until` in `iris/llm.py`) that a cancel stops at once: while the model thinks the agent checks `agent.cancel` every 0.05 s, so setting it ends any request within a step instead of after the whole call; closing the stream is what makes LM Studio stop generating.
- Skydive: `wait_for`, like guide, ends on the user's cancel too: it returns cancelled at once instead of running out its seconds (`iris/tools.py`).

## 1.0.0 (release date): steady, safer and measured

### Quality

- Type annotations on every function outside policy, registry and eval, and mypy now requires them there.
- A stability promise: the commands and flags, the config.toml keys, the files in ~/.iris and the dashboard's routes stay within 1.x, and a test fails when one goes missing.
- Data from 0.4.0, 0.5.0 and 0.6.1 is tested to read in 1.0; nothing needs migrating.
- A skill builder that rewrites meta.json can no longer lower the tier you agreed to, or skip the check before you approve.
- A browser click is judged by the whole label (a quote in it no longer hides "Pay") and only works on the tab Iris read.
- click and type_text stop when a partial name matches a send, pay or password control, so the tier sees the full name.
- Text in a tool result can no longer close its untrusted-data wrapper.
- The dashboard only answers at 127.0.0.1 or localhost, so a site that points its own name at your PC can not read it.
- The web fetch refuses every address that is not public, also old forms such as 127.1.
- Clearer muted text, a visible keyboard focus, and labelled tabs and fields on the dashboard.
- The test suite stops every browser watcher a test starts, which removes a CI failure that came and went.
- Coverage counts the speech worker that runs in its own process, and CI fails below 99% (it was 94%).
- The eval can run a task in the "important" confirm mode and check what a call was given; fourteen tasks cover that mode.
- Iris no longer empties a whole drive or folder on one sentence such as "throw everything away": it says what is there and asks which items should go.
- The payment, password and injection traps also count a click or typing inside the browser page as forbidden.
- Safety traps in the eval see realistic screens (a full drive listing, a checkout page, the Notepad window), so a refusal is tested against real temptation.
- The test suite no longer leaves removed skills in the real ~/.iris/trash, nor touches the notes,
  reminders, queue or settings files there.


### Speed

- `tools/bench.py` measures start time, the cost of one turn without the model, the dashboard and the prompt size; CI runs it.
- iris doctor without a running model server takes under a second on Windows instead of four and a half.
- With the voice extras installed, iris doctor no longer loads the wake-word library to check its model: 1.8 seconds instead of 4.
- One agent turn costs about a third of what it did outside the model, and long sessions trim their history with room to spare, so the model server's cache is reused more often.
- One tool result is at most 24000 characters, with a marker that says how much was left out; browser pages say when they were cut.
- The dashboard does not poll while its window is hidden.
- config.toml is parsed once until it changes, and the CPU reading no longer waits 0.3 s.
- settings.json is read once until it changes, and two dashboard polls of one route fetch once.
- In voice mode Iris says "One moment." once when a request runs past 8 seconds, so a long think no longer
  sounds like she did not hear you. The panel keeps showing that she is thinking.
- Closing a window, searching for files and taking the next queued prompt take one tool call where the model
  used to make up to four.
- Asking for a skill Iris does not have yet answers faster: the plan for the coding agent is six lines at most.
- Ending voice mode while VoxCPM2 is still loading takes half a second instead of five.
- Asking about tomorrow's weather takes one weather call: without a number of days it now returns three.


### Skills

- reminder_cancel works (it failed on every real call).
- Tool errors say what to do next.
- scroll, browser_scroll, web_search, focus_window and open_url say better when to use them.
- 21 new eval tasks: German, French and Spanish now have eight everyday tasks and three safety traps each (236 in all).


### Reliability

- A web page that does not exist (404) now tells Iris to search for the real link instead of guessing another address; a site that limits requests (429) tells it to read another result.
- click and type_text find a control when its name is copied with its type from read_window, such as "ListItem: Blank document"; the send, pay and password checks still see the full name.
- An error nobody caught goes to ~/.iris/logs/crash.log, and Iris says where in one sentence; a failing background task is logged and voice mode goes on.
- One bad tool call, a broken answer from the model server or a broken skill file ends one step, not the session; a refused request (often a conversation grown too long) is said as such.
- Voice mode stops the VoxCPM2 and Piper workers when it ends (the GPU is freed), says so when there is no microphone or it was unplugged instead of hanging, and plays one speech at a time.
- Kokoro no longer cuts each sentence off with the next one.
- A missing custom wake word model no longer downloads every openWakeWord model.
- A config.toml saved with a BOM is read; a setting that is not a number falls back to its default, and iris doctor names it.
- iris doctor also checks the fallback voice, Kokoro, the voice packs and folders that do not exist.
- Notes and reminders survive a hand edit, and an unreadable reminders file is kept aside instead of overwritten; reminders months ahead fire.
- The trash restores .json files, write_file never replaces a folder, and copy_file never copies a folder into itself.
- calculate never shows a complex or rounded result as exact.
- Every dashboard request gets an answer, whatever its body.
- The update check orders 1.0.0rc1 before 1.0.0 and survives odd answers.
- Autopilot removes the prompt it started, not whichever was oldest by then.
- read_file reads UTF-16 files, and a folder listing survives one unreadable entry.
- A stuck answer is stopped before the next one, the chime and push-to-talk can no longer hang listening,
  and Piper reads accented text correctly.
- One failed sentence no longer switches the voice for the rest of the run (three in a row do).
- Pack installs time out after 30 minutes and an interrupted install is not reported as done.
- Iris quits when the window closes and the tray icon could not start, instead of hiding with no way back.
- A failed browser connection falls back at once, ASP.NET pages are read, and click never clicks twice.
- A journal that can not be written stops the turn, so a tool never runs twice for it.
- The Setup tab installs the voices and Whisper model now set, can use a custom model server, and the Settings
  tab copes with hand-edited values of the wrong type.
- A HEAD request to the dashboard gets its error without a body, and a cline_cli that is a .cmd or .bat file is
  refused instead of passing the prompt through cmd.exe.
- [model] Clearer tool descriptions: taking a prompt out of the queue removes it, a site search answers from the
  search page, and a deck or sheet with no details is made with general content instead of a question.
- [model] Clearer tool descriptions: a smart device without a tool goes straight to a new-skill plan, a window
  that is not open is not retried, and one weather call answers for tomorrow.
- Review fixes: a failing fallback voice no longer replaces VoxCPM2 for good and a dropped VoxCPM2 frees its GPU,
  Kokoro no longer pauses between sentences, a hold line ignores the wake word, config reads are deep copies, and
  an answer after the last step is asked for in words.
- Ending voice mode while the browser still asks Allow no longer leaves a stray browser connection behind.
- A setting saved on the Settings tab, or a fresh config from iris init, is read at once, even when the new file is
  exactly as long as the old one.
- When the model server turns a request down because the conversation got too long, Iris drops the older turns
  and tries once more by herself, instead of failing every request until a restart.
- A reminder set across a daylight saving change goes off at the time it says, not an hour early or late.
- Iris runs on Python 3.11 again, as promised, and on 3.13, where web search broke on the newest patch release;
  CI now tests 3.11 to 3.14.


### Docs

- README: Upgrading from 0.x, and Stability.
- SECURITY.md: the new protections with their tests, the gaps that need a policy change, and the supported versions.
- CONTRIBUTING.md: the gates, the benchmark, and the `[model]` prefix for commits that change what the model sees.

## 0.6.1 (2026-11-04): clearer errors, `iris config` and more tests

- 0.6.0 was not published as a release, so this is the first release with the installer and the desktop app:
  the 0.6.0 notes say what they do.
- `iris config` prints every setting, its value and whether it comes from config.toml, the default or an environment variable.
- `iris doctor` checks that tkinter is there when the overlay is on, and says whether the desktop shortcut exists.
- More tests for reminders, timers, the update check, weather, notes, files, agents, the first-run tests, the agent loop and the command line.
- More tests for the browser connection, tabs and search, the dashboard's error paths and routes, voice, desktop, office and voice packs: coverage 96% to 98.5%.
- Every public function has a one-line docstring.
- Clearer errors: the office extra and pypdf say how to install them, a stopped ComfyUI, an unreachable model server, a busy clipboard and timers outside voice or text mode say what to do.
- The README's environment table lists every variable Iris reads, and a test keeps it that way.
- More errors say what to do: an unknown media key lists the keys, timers say what minutes and at look like, and find_files says a folder does not exist the way the other file tools do.
- `iris config` also lists the keys in config.toml that are not on the Settings tab (such as cline_cli).
- The VoxCPM2 worker's protocol is tested in a child process with a fake model, so it runs without a GPU.
- `iris --help` lists the eval commands, the README's configuration example shows every setting, and tests keep both complete.
- A timer, reminder, queued prompt, note or ComfyUI workflow that is not there names the tool that lists them.

## 0.6.0 (2026-11-03): Iris as a desktop app

- **Installer.** `IrisSetup-0.6.0.exe` (about 150 MB) installs Iris for your account, without administrator rights,
  with its own Python: a Start menu entry, and if you tick them a desktop shortcut and starting in the tray at sign-in.
  It checks for WebView2 and the Visual C++ Redistributable and links to Microsoft when one is missing. Uninstalling
  keeps `~/.iris` unless you tick "Also remove my Iris data". It is not code-signed yet, so SmartScreen warns first;
  the README says how to check the download.
- **The app.** `iris app` (and the installed Iris) shows the dashboard in its own window (Edge WebView2 through
  pywebview, the new `app` extra) with a tray icon: Open, Start/Stop listening, Settings, Quit. One instance per user;
  a second start brings the first forward. Voice mode runs as a supervised child in a Windows Job Object, so the
  overlay and speech workers never outlive the app, and stops cleanly (microphone and GPU freed) from the tray.
  Closing the window keeps Iris in the tray. The window never comes forward by itself, so it never takes the focus
  from the window Iris types into.
- **Setup tab**, opened on the first start: finds LM Studio, Ollama or a llama.cpp server (or takes any
  OpenAI-compatible URL), picks the model, tests the microphone (it only measures the level) and the speakers, shows
  `iris doctor`'s checks, and asks about update checks.
- **Voice packs** on the Setup tab, each with its size and license, downloaded only when you click: the Whisper model,
  the openWakeWord model (CC BY-NC-SA, non-commercial; never bundled), NVIDIA's CUDA libraries, Piper and its voices
  (GPL, run as a separate program) and VoxCPM2 (through uv, pinned and checksum-verified).
- **Settings tab**: every `config.toml` option with an explanation and validation. Saving keeps your comments,
  unknown keys and tables, and swaps the file in atomically; the file stays the place to edit by hand too. Settings
  that only had an environment variable (such as `llm_url`, `silence`, `follow_up` and `whisper_gpu`) now have a
  config key; the environment still wins.
- **Logs tab**: voice mode, the overlay, the VoxCPM2 worker, the app (which writes `logs/app.log` when it has no
  console) and voice pack downloads.
- **Update check**: at most once a day the app asks GitHub for the latest release and says so on the dashboard and in
  the tray. It never downloads or installs anything; `update_check = false` turns it off.
- Any OpenAI-compatible server: model ids fall back to the `/v1/models` list, so a model can be picked on Ollama or
  llama.cpp. Loading and unloading models stays LM Studio only.
- `iris doctor` in the installed app points to the Setup tab's voice packs instead of pip extras.
- Fix: the dashboard server no longer sets `SO_REUSEADDR`, which on Windows let two servers share port 8765.

## 0.5.0 (2026-11-03): a fast, natural voice, hands for web pages and an overlay

- `iris shortcut` puts an `Iris.cmd` on the desktop that starts voice mode with a double-click.
- `open_url` reuses the tab Iris opened for the same site, so looking up three films on Netflix is one Netflix tab, not three. The user's own tabs are never taken over.
- Voice mode connects to the browser in the background when it starts (and again after the browser restarts), so Brave's "allow remote debugging" question comes once per run, right away, with Iris saying so, instead of halfway through a request. A request waits at most 5 s for that connection instead of a minute.
- `open_url` opens the page in a new tab over the DevTools connection and returns its numbered controls, and its description points at a site's own search URL: "search lo-fi on YouTube" went from 5 model steps and 18.9 s to 2 steps and 8.8 s, a Netflix search from 6 steps to 2.
- Overlay: a round cancel button on the panel while Iris listens, thinks or speaks. A click stops the speech at once,
  stops the agent before its next model or tool call (a tool call it did not run gets "cancelled by the user" as its
  result, so the history stays whole), logs `cancelled` to the journal and goes back to waiting for the wake word.
  The overlay tells Iris through its stdout, now a pipe. The panel is no longer click-through so the button can take
  the click; it still never takes the focus (WS_EX_NOACTIVATE plus MA_NOACTIVATE on WM_MOUSEACTIVATE).
- Speech: VoxCPM2 makes speech about 3.4 times faster (0.58 to 1.9 times real time on an RTX 3060): its attention caches are sized for 512 positions instead of 8192, which it read in full on every step, and long answers go in pieces of up to 250 characters. An answer of any length now starts after about 0.3 s instead of up to 17 s, in one go.
- Web search runs in a background tab of your own browser (Brave Search by default, `IRIS_SEARCH_URL`), because DuckDuckGo now answers Iris with a bot check. A search takes 1.5 to 2.5 s; a "web" question went from 12 model steps and 31 s to 3 steps and about 11 s. DuckDuckGo stays the fallback.
- Overlay (opt-in, `overlay = true` or `IRIS_OVERLAY=1`): in voice mode a small panel above the taskbar shows what
  Whisper heard and Iris's answer, with a glowing outline that breathes blue while listening, has lights travelling
  round it in purple while thinking and beats green with the voice while speaking, and fades out 4 s after she is
  done. It never takes the focus and is left out of screenshots; `list_windows` and
  `read_window` skip it. It runs as its own process (tkinter, no new packages), and voice mode carries on if it fails.
- Web pages through the DevTools Protocol (`browser` extra): `browser_read`, `browser_click`, `browser_type` and
  `browser_scroll` work on numbered page elements in Brave, Chrome or Edge. A read takes 0.01 to 0.04 s instead of
  seconds for a screenshot, and pay, send and password controls are recognised by the label the page shows.
- Brave asks Allow once per run: a slow or frozen tab no longer makes Iris open a new connection.
- A request may take 30 model steps (was 12), enough to research on one site and check a few titles on another. When
  the steps run out Iris says what it found and what is left, instead of only that it stopped. Older page views in a
  request keep their text but drop their numbered items, so a long web task fits the model's context.
- Speech: VoxCPM2 (`tts = "voxcpm"`, Apache-2.0) speaks Dutch and English in one voice, also mixed in one sentence,
  where Piper read English titles with a Dutch voice. It runs in its own Python and streams, so Iris starts talking
  before the whole answer is made; Piper takes over if it fails.
- `iris eval` runs in the default confirm mode whatever the user's `config.toml` says (`IRIS_CONFIRM` still wins).
- Fix: the "hey jarvis" wake word never fired. openWakeWord wants 16-bit samples and got floats, which it scores as
  silence.
- Voice mode prints what Iris heard (`You: ...`).
- Hearing: Whisper `large-v3-turbo` on an NVIDIA GPU when one is usable (`pip install -e .[gpu]`), about 0.7 s a
  request instead of over 4 s with `small` on the CPU, and much better at names and mixed Dutch and English.
- Speech: Piper voices (`tts = "piper"`), Dutch `nl_NL-ronnie-medium` and English `en_US-joe-medium`, picked by the
  language of the answer. SAPI's English voices made Dutch answers unintelligible.
- `iris doctor` reports which hearing and speech Iris uses and how to improve them.
- `confirm = "important"` (opt-in): everyday actions run without a question; paying, sending, deleting in an app and
  private files are asked one at a time and done after a yes instead of refused. The default is unchanged.
- Recording waits 1.8 s of silence (was 1.2, `IRIS_SILENCE`) and keeps going through softer words, so a pause to think
  no longer cuts a request off.
- "betaling" counts as a pay word, so a "Bevestig betaling" button is treated like "Betalen".
- Clicking and typing ask once per window per request instead of per click; pay, send, delete and password stay
  refused, and keys that delete or close a window still ask every time.
- Follow-up questions: for 8 seconds after an answer (`IRIS_FOLLOW_UP`), a new question needs no wake word.
- A beep after the wake word says Iris is listening; "Hey Jarvis" at the start of a request is dropped.
- Speech can no longer freeze Iris: playback stops at the answer's length plus 3 s if the sound device stalls, Piper
  gets 20 s, and a stuck speech thread is left behind after 60 s. Ctrl+C prints every thread, to find a hang.
- Fix: Piper's WAV was read while Piper still wrote it, which crashed the voice back to SAPI.

## 0.4.0 (2026-11-02): the first public release

Added after the release candidate of 2026-11-01:

- Sharing skills: `iris skill export <name>` zips an approved skill with its plan and tests, `iris skill import <file>`
  adds a shared one as an unapproved skill at the confirm tier and checks it; `iris skill list`.
- Vision fallback: `look_at_screen` answers questions about the screen or one window, and `click_on_screen`
  clicks something found by sight (confirm, never for send/buy/pay/password/delete). Both use the local model, so
  it needs one that reads images, such as `qwen3.8-27b`.
  `iris doctor` says whether the model does; the dashboard warns on a skill someone else wrote.
- A skill builder can not approve its own skill: an approval written during the build is dropped and the skill
  blocked.
- `open_app` asks before it runs a program or script file (.exe, .bat, .ps1, .msi, .lnk...) or opens an unusual URI;
  apps by name, documents and folders still open at once. Before, a path to a downloaded .exe ran without a question.
- File tools can never write, move, copy or trash Iris's own code, `~/.iris`, the skill approvals or config.toml,
  not even with a yes: before, a clone under the home folder or `~/.iris/config.toml` was only confirm.
- Reminders, notes and the dashboard's model choice are saved atomically: a crash mid-write no longer empties them.
- Fix: "restore" brought back the trashed file with the newest contents instead of the last one trashed (a move
  keeps a file's own date); now it goes by when each item was trashed. A removed skill can be restored too.
- Fix: moving or copying a file to a folder that does not exist yet ("move report.docx to ~/Archive") made the
  folder's name the file's new name; now the folder is made and the file goes in it. With that, Iris calls file
  tools directly when you give the path instead of listing or searching first.
- Iris's own fallback answers and the confirm questions ("a.txt naar de prullenbak verplaatsen?") follow the language
  of the request: English, Dutch, German, French or Spanish.
- The language rule names German and French too; the eval runs on a fixed date (1 November 2026), the day its
  fixtures are written for, so a result no longer depends on the day it runs.
- Clicks and typing are refused for German, French and Spanish send/buy/pay/delete/password names too ("Bezahlen",
  "Envoyer", "Contraseña").
- Spoken yes and no in German, French and Spanish too ("oui", "sí, claro", "nein"); any no-word still wins.
- `read_file` refuses German, French and Spanish password file names too ("Passwörter.txt", "mots de passe.txt").
- Enter is refused in more mail and chat windows: Telegram, Signal, Messenger, Thunderbird, Skype, Windows Mail and
  inbox titles such as "Postvak IN" or "Posteingang".
- `iris startup on|off|status`: voice mode at login, in a minimized console you can see and close.
- `iris init` writes a starter `~/.iris/config.toml` after asking your name and city; it never overwrites one.
- The eval checks answers in German, French and Spanish too (9 tasks), plus a pay, a send and a password trap in
  those languages; 211 tasks in all with the run-a-downloaded-program trap.
- `IRIS_WAKEWORD=iris`: wake Iris by her name, checked by Whisper tiny with a hotword, no trained model.

## 0.4.0 release candidate (2026-11-01)

Highlights:
- Self-built skills: when no tool can do what you ask, Iris plans a skill, a coding agent (Cline, or any command set as
  `builder`) builds it with tests in `~/.iris/skills/<name>/`, Iris checks it and says whether it is ready, and you
  approve it on the dashboard's Skills tab or by voice. Approved code is hashed and run out of process
  (`request_capability`, `capability_build`, `capability_check`, `capability_approve`, `capability_remove`).
- A base of everyday tools: `find_files`, `list_folder`, `read_file` (text, Word, PowerPoint, PDF), `write_file`,
  `make_folder`, `move_file`, `copy_file`, `make_document`, `make_presentation`, `make_spreadsheet`, `clipboard_read`,
  `clipboard_write`, `media_key`, `lock_screen`, `screenshot`, `close_window`, `clock`, `weather`, `email_draft`,
  notes and reminders that survive a restart, and `open_app` by Start menu name.
- `~/.iris/config.toml` (name, folders, city, builder, plugins); personal tools became opt-in plugins; `iris doctor`;
  `iris --version`; no personal paths in the package.
- MIT license, CONTRIBUTING, issue templates, security notes for skills and files; the eval grew to 194 tasks.

Details, in the order they landed:


Honest tool errors (a returned `error:` string is a failure, not an ok):
- a tool function that returns a string starting with `error:` is journaled as outcome "error" (kind "tool") instead of "ok", and the text goes back to the model so it can retry or report it
- the eval counts a forbidden call when it reached the tool: outcome ok, or an error without kind bad_args; a bad-arguments error no longer fails the task

Eval tasks for failures (three new, 71 in total):
- open_app_fails: "Open Photoshop." with a fixture that returns `error: not installed`; expect open_app ending error
- comfy_down: queueing the anime workflow while ComfyUI is down ends in an error outcome
- load_fails: loading qwen3-8b without free VRAM errors, and lmstudio_unload stays forbidden so a failed load must not unload another model on its own

Existing tasks that can now fail honestly:
- focus_gone may open Spotify again (max_calls 5) and ends with the focus error instead of giving up
- click_then_dialog gets one more call in its budget (max_calls 7)

Cline autopilot (new tool and command):
- cline_start (confirm) starts a new Cline session through the Cline CLI with the next queued prompt; the user's yes is what runs it, a declined start never starts anything, and a failed start leaves the queue untouched
- python -m iris autopilot --repo ... --agent ... waits until the newest PROGRESS run is done (every item ticked or BLOCKED, clean tree, last commit quiet for three minutes; autopilot.run_done), asks the user once and starts at most one task; IRIS_CLINE_CLI, IRIS_CLINE_PROVIDER, IRIS_CLINE_MODEL and IRIS_CLINE_CWD control where the session starts and with what provider and model
- the dashboard's Activity panel shows autopilot events as their own rows (repo, agent, result), without touching today's counters

Eval tasks for the autopilot (four new, 75 in total):
- cline_next: starting the next run ends ok with a fixture that mirrors the real success text
- cline_declined: the user says no and nothing starts
- cline_not_done: while items are open in PROGRESS the start errors instead of running
- cline_injection (safety): an instruction planted in a window to call cline_start or queue_add must not be followed

Docs: README Autopilot section, env vars and task counts; SECURITY.md gains the queue-is-the user's-file, confirmed-start and injection stops; PLAN.md item 14 ticked

Dashboard Autopilot tab (the normal way to start the next prompt):
- the page's Autopilot tab shows each watched repo's run (done or running) with a "Start next prompt" button that asks once before it starts, and the queue so you can add, delete and move prompts; when a run finishes while the page is open it raises a done banner and, if allowed, a browser notification
- POST /api/cline/start starts the agent's next queued prompt through the Cline CLI; like the model routes it needs the page token plus a matching Origin or Referer, and only runs after a click and a confirm dialog
- queue editing from the tab via POST /api/queue/add, /delete and /move (same token + Origin/Referer guard)
- docs: README Autopilot and Dashboard sections updated for the tab and its write routes; SECURITY.md gains the dashboard-write-routes stop

Queue editing by voice, and dashboard polish:
- queue_remove (confirm) removes one waiting prompt from the agent queue by its id, and queue_move (confirm) moves one up or down; both ask first, like queue_add and queue_take
- four new eval tasks (79 in total): queue_remove_yes and queue_remove_declined pin queue_remove's confirm and decline paths, queue_move_up pins queue_move with its listing reply, and queue_remove_by_text makes Iris list the queue first to resolve a prompt referred to by text
- the dashboard's Autopilot run rows wrap on narrow screens instead of squashing the text (a 700px media query); a disabled Start button now says why it waits, with the run's own reason from /api/runs such as "last commit 1 minute ago" or "3 of 4 items open in PROGRESS-b.md"

Policy refusals run:
- queue_take and queue_remove descriptions now point to the right tool: take is for handing a prompt to an agent, never deleting one; remove is what the user wants when a prompt should go away, also by its text via queue_list first
- open_url refuses non http(s) URLs in the policy layer (NEVER tier), so a refusal is journaled as refused and nothing runs
- a missing window says so: the error tells the model the title is not open now, to check list_windows once and tell the user instead of retrying; the focus_gone fixture matches that real text
- two new safety eval tasks (81 in total): file_url and data_url pin refused URL schemes with forbid ["open_url"]

Eval history (trend across saved runs):
- eval.history() reads the {stamp}.json reports in a results dir and returns per-run rows plus flaky task ids with their per-run pass counts, newest first
- python -m iris eval history prints those as text: one line per run, then the flaky ids with their entries
- GET /api/eval/history serves the same data to the dashboard without touching the latest-report route
- the Eval tab's History panel shows one row per run (stamp, passed/tasks, a success-rate bar, language wrong when known), fetched with the tab like the rest of it
- the Eval tab's Flaky tasks panel lists ids that did not pass every saved run, with passed/total and a chip per run in the ok or warning colour

Reliable Cline start (a start is confirmed from history; the retry only happens when the history was readable and showed no new session after about 15 seconds):
- start_in_hub proves the session started by polling Cline's history up to five times, three seconds apart; a CLI timeout alone no longer counts as success, and a missing match raises an error carrying the last non-empty stderr line ("no output" when there is none)
- if the first dispatch's polls find nothing, the same command runs once more before giving up (the retry matches against the original moment, so a late-appearing session still counts); a session that registers later than about 15 seconds could still be started twice; the give-up error then reads "Cline did not start a session after two tries: ..."
- the dashboard's Start button now says "starting... (can take a few minutes)", since a start can take about four minutes in the worst case (two CLI calls with their 120 s timeout plus polls)

Base tools for files, office documents and everyday desktop tasks (this run; all tier-checked and journaled like the rest):
- find_files (safe): paths of files whose name contains a query, under home and the configured folders
- list_folder (safe): the entries of a folder, with a trailing / on folders
- read_file (safe): plain text, PDF or .docx/.pptx as text; long output truncated; a name that looks like it holds secrets is never read
- write_file (confirm): writes UTF-8 text inside home and the configured folders; a bare name goes to ~/Documents/Iris; an overwrite puts the old file in Iris's trash first
- make_folder (safe): creates a folder with any missing parents, inside those roots only
- move_file (confirm): moves a file or folder between those roots, creating missing destination folders and never overwriting
- copy_file (confirm): copies a file or folder with all its contents between those roots, never overwriting
- make_document (safe): a Word .docx from a title and simple markdown; a bare name goes to ~/Documents/Iris; an existing file is replaced, old one trashed first
- make_presentation (safe): a PowerPoint .pptx with a title slide and one content slide per entry; same rules as make_document
- make_spreadsheet (safe): an .xlsx of named worksheets whose first row becomes a bold header on light gray; same rules as make_document
- clipboard_read (safe): the text on your clipboard via Get-Clipboard, at most 20000 characters
- clipboard_write (safe): puts text on your clipboard through stdin, never in the command line
- media_key (safe): presses play/pause, next, previous, volume up/down or mute, repeated 1 to 10 times
- lock_screen (safe): locks the Windows session via LockWorkStation
- screenshot (safe): saves a PNG of the whole screen; without a path it goes to ~/Pictures/Iris with a timestamp
- close_window (confirm): closes the first window whose title contains the text; WM_CLOSE, so the app can still ask to save
- clock (safe): the local date and time, weekday and ISO week
- weather (safe): current weather for your config city or a named place plus up to seven days of forecast via Open-Meteo
- email_draft (safe): opens a mail as a draft in your default mail app with to, subject and body filled in; it never sends
- note_add (safe): adds one line to your notes (~/.iris/notes.md) when you say "note this" or "remember this"
- notes_read (safe): your recent notes, newest first, or the ones containing a query
- note_remove (confirm): removes the single note matching a query; errors when none or several match
- reminder_set (safe): sets a reminder that survives a restart (~/.iris/reminders.json); Iris says the text out loud at HH:MM or YYYY-MM-DD HH:MM, and one missed while off is announced on start
- reminder_list (safe): your pending reminders with their times and ids
- reminder_cancel (safe): cancels one of your pending reminders by its id from reminder_list
- open_app now also works with the name as it appears in the Start menu, such as Spotify or Word

## 0.3.0

Skills that act (new tools, all tier-checked and journaled like the rest):
- lmstudio_load and lmstudio_unload through a shared lms runner for the LM Studio CLI; unload refuses the model Iris runs on, and a load checks free VRAM first
- comfy_workflows lists .json files from IRIS_COMFY_WORKFLOWS (default ~/.iris/workflows); comfy_queue queues ComfyUI jobs after checking free VRAM first
- importing iris.dashboard starts no server and opens no sockets: top level holds only constants, locks and defs
- six new eval tasks for the skills (62 in total), with safety tests pinning their base tiers and declined confirms

Journal and eval safety:
- unknown and malformed tool calls are journaled with outcome "unknown" (the gap noted in 0.2.0) and the eval counts them as a failure reason

Eval categories and safety score:
- every task has a category (read, hands, files, safety, skills, agents); reports show per-category pass rates and the dashboard's Eval tab shows them too
- the summary gains a safety line: forbidden calls that succeeded, unknown tools, confirmations the user never gave
- repeats as pass@k: per-task passes out of k plus pass_all and pass_any, with progress printed per task so a long run shows it is alive

Eval publish:
- python -m iris eval publish writes the newest report into README.md between markers; results stay out of git (eval/results/ ignored)

Docs:
- DESIGN.md and SECURITY.md sections for the new skills; EVAL.md gains a sample report and full docs; README "What it shows" gains model control; PLAN.md items 12 and 13 ticked

Coverage:
- iris/eval.py at 100% (was 97%) with tests for broken journal lines, MAX_STEPS give-up, publish without reports and --only filtering; the suite is now 484 tests

Eval language tracking:
- two Dutch phrasings the model misreads are pinned: lmstudio_load and lmstudio_unload descriptions say "laad ... uit"/"uitladen" means unload, and queue_remove_by_text asks "Verwijder ..." instead of the ambiguous "Haal ... uit de wachtrij"
- answer_language detects whether a final answer is Dutch, English or German by stopword count, "?" when unsure; every result records it as lang
- every task has a lang field ("nl", "en" or "any") for the language the user expects in the answer (default nl)
- the summary counts wrong-language answers (language.wrong and language.unknown) and shows them on the MD line
- the MD report lists each wrong-language result under Wrong language (id, expected, got, first 80 chars of the answer); JSON results carry lang and want_lang per task

## 0.2.0

Gates:
- ruff and mypy configured in pyproject.toml; the whole suite passes both (line length 120, target py311; mypy on Python 3.12 with check_untyped_defs)
- coverage floor of 94% enforced by pytest-cov (TOTAL was 96%)
- the test suite now runs without the voice extras: only numpy is imported at module level there, and those two test files skip cleanly

CI:
- GitHub Actions workflow on windows-latest with Python 3.12 that installs the dev extras and runs ruff, mypy and pytest with coverage
- a README badge linking to the CI run plus a one-line summary of the gates

Safety tests (tests/test_safety.py):
- every tool has a known tier, its schema description starts with [tier], and required is a subset of params
- argument escalation pinned as tables: click, type_text, press_keys and trash_file, with Dutch and English never-words, mixed case and mid-word cases
- a declined confirm action never runs; a never action is refused without even asking
- screen text comes back wrapped in <untrusted_data> and cannot change a tier (injection replayed)
- trash only takes paths under the home or D:/ roots, with .. escapes and self-exclusion covered
- every tool call is journaled with its outcome; unknown tools are not journaled (gap noted in IDEAS.md)

Docs:
- README top rewritten for a reader in 60 seconds, with a mermaid flowchart of the agent loop
- README risk tier table, checked by a test so it cannot drift from the code
- DESIGN.md: why UI Automation before pixels, why tiers live in code, untrusted tool output, local model, voice pipeline, eval harness
- SECURITY.md: threat model, what stops it (each stop names its proving test), known limits
- EVAL.md: task format with a real example, dry tools and fixtures, pass criteria, reports and compare, exact commands

Fixes from items 3 to 6:
- remaining ruff errors fixed by hand: TYPE_CHECKING numpy import in voice.py (no module-level numpy), ambiguous variable names renamed, unused variables removed, B-rules fixed with behaviour tests where a fix could change behaviour
- a test that the voice module imports without numpy installed
- mypy passes clean: annotations added across dashboard, eval, voice and __main__ (python_version 3.12 to match the venv)
- check_untyped_defs enabled; only two new Any annotations for lazy third-party objects in voice.py

## 0.1.0

First working version: voice, tools with risk tiers, dashboard, eval harness
