# Ideas

One line per idea that is not planned yet.
- ruff format --check fails on 72 of 84 files in iris and tests; the house style predates it, so decide whether to adopt ruff format repo-wide
- Skydive: speak the first sentence of an answer while the model is still writing the rest (stream=True in llm.chat); small gain while answers are one sentence
- Skydive: close a prefetch's HTTP request when _handle drops it, if `iris timings` shows many misses on a one-slot model
- Skydive: a background watcher of the window in front, so the model hears what changed while it was thinking (only if after: lines and wait_for turn out not to be enough)
- Skydive: guide mode, a series of point_at steps that waits (wait_for) until the user did each one
