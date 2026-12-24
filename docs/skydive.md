# Skydive mode: OpenAI's fast computer use, on a local model

In December 2026 OpenAI shipped Skydive, a mode of the ChatGPT desktop app that drives a Mac about ten times faster
than its earlier computer use. This page is how Iris takes the same ideas to a local model on Windows: what Skydive
does, which parts a local model can match, how each one works in Iris, what was measured, and what stays out of reach.
The README's [Skydive mode](../README.md#skydive-mode) section has the short version; docs/ARCHITECTURE.md lists every
code path.

## What makes Skydive fast

From OpenAI's own description:

- **No screenshot loop.** Older computer use asks for a screenshot, sends it, decides, acts, and asks for the next
  screenshot to see what happened. Skydive streams a live video of the desktop, so the model sees the screen while
  its actions run and notices time passing.
- **Voice goes straight into the model** as audio, so it often starts on the first step while you are still talking.
- **Control stays with you.** Moving the mouse takes over; it pauses before sending a message or deleting a file.
- **It can show instead of do:** it draws on the screen, circles where to click and teaches a task.
- **Accuracy comes from the model.** On OSWorld 2.1 it was as accurate as the old harness, about five times faster.

## What a local model can match

No local model takes a live desktop video at several frames a second and calls tools. So Iris keeps its turn-based
loop and removes the waiting around the model instead. Each row is a separate change with its own tests.

| Skydive habit | In Iris | File |
|---|---|---|
| Fixed commands are instant | Reflexes: a whole short command in five languages ("pauze", "louder", "hoe laat is het") runs its safe tool with no model call, through the same tier check | `iris/reflex.py` |
| Starts while you talk | At the first 0.5 s pause Iris transcribes once; a reflex acts at once, anything else is sent to the model early (a prefetch) and that first step is used when your final words match | `iris/voice.py`, `iris/agent.py` |
| Sees the result of its action | click, type_text and press_keys end with `after:`, what changed in the window once it settled | `iris/tools.py` |
| Many actions a minute | The model may send several steps at once; Iris runs them in order and stops at the first failure | `iris/agent.py` |
| You can take over | Moving the mouse more than 6 px or pressing a key while Iris acts cancels the request | `iris/takeover.py` |
| Knows what you look at | In voice and text mode every request says which window is in front, so "close this" needs no question | `iris/agent.py` |
| Shows instead of does | `point_at` frames a control, `point_on_screen` frames what the model sees, `guide` teaches a few clicks one step at a time; none of them clicks | `iris/pointer.py`, `iris/tools.py` |
| Waits for slow apps | `wait_for` waits until a window or a text is there instead of the model checking again and again | `iris/tools.py` |

## Measured

On one Windows PC with an RTX 3090, Iris on `qwen3.8-27b` in LM Studio:

| What | Before | After |
|---|---|---|
| A fixed command such as "scroll naar beneden" | 26 s, 4 model calls | 0.03 s, no model call |
| "Hoe laat is het?" | 2.4 s, 2 model calls | no model call (16 ms) |
| End of speech to the answer, with the prefetch at the first pause | median 2.2 s | median 0.37 s, 6 of 6 reused |
| Finding a window, which every click, type and read does | 1.4 s with a slow app open | under 1 ms |
| Looking at the screen, capture only | 0.5 to 0.9 s | about 0.1 s |
| Finding a spot in a picture of the screen (`tools/locatebench.py`) | median 10.8 s, 19 of 20 found | median 2.2 s, 60 of 60 found |
| Your last word to the answer, one short request after a start | 14 to 17 s | 7 to 8 s |
| The same, after 7.5 s of speech with a model that had not read its prompt yet | 11 to 12 s | 3 to 4 s |
| Replacing 130 characters in a field | about 1.3 s key by key | 0.41 s in one call |

The eval (`python -m iris eval --repeat 3`) is the check that none of this made Iris less accurate: every part was
merged only when the tasks it shares with the main branch passed at least as often. `iris eval-compare` prints that
like-for-like line. `tools/bench.py` measures without a model; `tools/livebench.py` drives a Notepad it starts itself
with the real model.

## What the real desktop found

Tests with fakes passed for all of these; running the code on a real PC did not:

- **A black screenshot.** The in-process capture drew into the memory device context's default 1x1 bitmap, because
  the new bitmap was never selected into it; the fake GDI accepted any call order. The fakes now behave like GDI and
  return black when a step is skipped.
- **The wrong monitor.** The pointer laid out its frame on the primary screen, so a control on a monitor left of it
  got its frame pinned to the wrong screen. It now uses the virtual screen.
- **A 1.4 second window lookup.** pywinauto's UI Automation desktop asks every top-level window for its properties;
  one slow app (a game window) made every lookup cost 1.4 s. Windows are now found through EnumWindows and only the
  window used gets a UI Automation wrapper.
- **A guide that finished on its own.** The pointer is a window too; once window lookups were fast, `guide` saw its own
  marker appear and took it for the user's click. The marker has its own title now, and Iris's window list skips it.
  A review then found the same mistake in three more places: a tooltip, an Alt-Tab and another app's changing title
  each looked like the click. Windows are now compared by handle, and tooltips are left out.
- **Prompt rules the eval disagreed with.** Saying "click always ends with after:" made the model double-check in the
  eval, whose dry tools never return that line; describing `wait_for` as "use it after starting an app" made the model
  start apps nobody asked for. Each was caught by comparing the shared tasks with the main branch, and rewritten.

## What stays out of reach

- Following a video at several frames a second, or scrubbing through one the way Skydive finds a frame.
- Canvas apps at hundreds of actions a minute: without named controls Iris looks at a screenshot, which takes the
  model seconds, not milliseconds.
- Skydive's accuracy on open-ended desktop tasks: that comes from a frontier model. Iris stays accurate by narrowing
  the job (named controls, risk tiers, the eval), not by matching it.
- Talking into the model as audio: Iris still transcribes first. The early pause makes up part of that.
