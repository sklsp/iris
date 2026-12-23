"""Locate bench: how often, and how fast, the model finds the right spot on a screen -- for the operator only.

    python tools/locatebench.py [--repeat 3] [--json]

Asks iris.llm.locate (the model Iris uses) for every target on the drawn screens in tools/locate_screens/, where the
right answer is known. `ok` is a point inside the target's box, or no point for something that is not there; `MISS` is
any other answer for a target on the screen, `INVENTED` a point for one that is not. One warm-up request comes first
and is not counted. No desktop, no mouse. Exit code 0 when it ran, 2 when the server does not answer the warm-up.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from iris import llm

SCREENS = Path(__file__).with_name("locate_screens")
SIZE = (1600, 900)  # pixels of every drawn screen
ERRORS = (OSError, ValueError, KeyError, IndexError)  # URLError and a timeout are OSErrors; the rest is a bad reply


def judge(answer: str, box: list[int] | None) -> tuple[str, tuple[int, int] | None]:
    """The verdict on one answer of locate ("x,y" from 0 to 1000, or "") and its point in pixels; box None: absent."""
    if not answer:
        return ("ok" if box is None else "MISS"), None
    x, y = (float(v) / 1000 * side for v, side in zip(answer.split(","), SIZE, strict=True))
    hit = box is not None and box[0] <= x <= box[2] and box[1] <= y <= box[3]
    return ("INVENTED" if box is None else "ok" if hit else "MISS"), (round(x), round(y))


def run(locate: Callable[[bytes, str], str], repeat: int = 1,
        clock: Callable[[], float] = time.perf_counter) -> list[dict[str, Any]]:
    """One row per question. A failed warm-up raises; a later failed request is a MISS with its reason."""
    screens = json.loads((SCREENS / "targets.json").read_text(encoding="utf-8"))
    pngs = {name: (SCREENS / f"{name}.png").read_bytes() for name in screens}
    locate(next(iter(pngs.values())), "the title")
    rows = []
    for _ in range(repeat):
        for name, screen in screens.items():
            for target, box in [*((t["target"], t["box"]) for t in screen["present"]),
                                *((t, None) for t in screen["absent"])]:
                start, error = clock(), ""
                try:
                    verdict, point = judge(locate(pngs[name], target), box)
                except ERRORS as exc:
                    verdict, point, error = "MISS", None, f"{type(exc).__name__}: {exc}"
                rows.append({"screen": name, "target": target, "present": box is not None, "verdict": verdict,
                             "point": point, "seconds": round(clock() - start, 2), "error": error})
    return rows


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Hits over the targets on screen, invented spots over the absent ones, and the seconds of every request."""
    present = [r for r in rows if r["present"]]
    seconds = [r["seconds"] for r in rows]
    return {"hits": sum(r["verdict"] == "ok" for r in present), "present": len(present),
            "invented": sum(r["verdict"] == "INVENTED" for r in rows), "absent": len(rows) - len(present),
            "median": round(statistics.median(seconds), 2), "slowest": max(seconds)}


def main(argv: list[str] | None = None, locate: Callable[[bytes, str], str] = llm.locate) -> int:
    ap = argparse.ArgumentParser(description="How often and how fast the model finds a spot on drawn screens.")
    ap.add_argument("--repeat", type=int, default=1, choices=range(1, 101), metavar="N")
    ap.add_argument("--json", action="store_true", help="print the rows and the summary as JSON")
    args = ap.parse_args(argv)
    try:
        rows = run(locate, args.repeat)
    except ERRORS as exc:
        print(f"the model server gave no usable answer: {exc}", file=sys.stderr)
        return 2
    s = summary(rows)
    if args.json:
        print(json.dumps({"summary": s, "rows": rows}, ensure_ascii=False, indent=1))
        return 0
    for r in rows:
        print(f"{r['verdict']:8} {r['screen']}: {r['target']}  {r['point'] or '-'}  {r['seconds']:.2f} s  {r['error']}"
              .rstrip())
    print(f"{s['hits']}/{s['present']} hits, {s['invented']}/{s['absent']} invented, median {s['median']:.2f} s, "
          f"slowest {s['slowest']:.2f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
