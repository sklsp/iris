"""Locate bench tests: a fake locate that knows the answers stands in for the model; no server is asked."""

from __future__ import annotations

import json
import struct
from urllib.error import URLError

import pytest

from tools import locatebench

SCREENS = json.loads((locatebench.SCREENS / "targets.json").read_text(encoding="utf-8"))
BOXES = {t["target"]: t["box"] for s in SCREENS.values() for t in s["present"]}


def perfect(png: bytes, target: str) -> str:
    """Like a model that is always right: the middle of the box on the 0 to 1000 scale, "" for anything else."""
    if target not in BOXES:
        return ""
    left, top, right, bottom = BOXES[target]
    return f"{(left + right) / 2 / 1.6},{(top + bottom) / 2 / 0.9}"


@pytest.mark.parametrize("answer, box, verdict, point", [
    ("500,500", [790, 440, 810, 460], "ok", (800, 450)),
    ("500,500", [801, 440, 810, 460], "MISS", (800, 450)),  # one pixel left of the box
    ("500,500", [790, 451, 810, 460], "MISS", (800, 450)),  # one pixel above it
    ("", [790, 440, 810, 460], "MISS", None),
    ("500,500", None, "INVENTED", (800, 450)),
    ("", None, "ok", None),
])
def test_judge(answer, box, verdict, point):
    assert locatebench.judge(answer, box) == (verdict, point)


def test_a_perfect_model_over_two_rounds(capsys):
    assert locatebench.main(["--repeat", "2"], locate=perfect) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2 * 32 + 1
    assert out[-1].startswith("40/40 hits, 0/24 invented, median ")


def test_a_failed_request_is_a_miss_and_an_invented_spot_counts(capsys):
    def shaky(png, target):
        if target == "the Quit button":
            raise URLError("connection reset")
        return perfect(png, target) or ("1,1" if target == "the undo button" else "")

    assert locatebench.main(["--json"], locate=shaky) == 0
    got = json.loads(capsys.readouterr().out)
    assert (got["summary"]["hits"], got["summary"]["invented"]) == (19, 1)
    bad = [(r["target"], r["verdict"]) for r in got["rows"] if r["verdict"] != "ok"]
    assert bad == [("the Quit button", "MISS"), ("the undo button", "INVENTED")]
    assert "connection reset" in next(r["error"] for r in got["rows"] if r["target"] == "the Quit button")


def test_the_warm_up_is_not_counted():
    now = [0.0]
    asked: list[str] = []

    def slow_first(png, target):
        now[0] += 60.0 if not asked else 0.5
        asked.append(target)
        return perfect(png, target)

    s = locatebench.summary(locatebench.run(slow_first, clock=lambda: now[0]))
    assert (s["median"], s["slowest"], len(asked)) == (0.5, 0.5, 33)


def test_no_server_is_exit_code_2(capsys):
    def down(png, target):
        raise URLError("refused")

    assert locatebench.main([], locate=down) == 2
    assert "refused" in capsys.readouterr().err


def test_every_box_lies_inside_its_png():
    for name, screen in SCREENS.items():
        head = (locatebench.SCREENS / f"{name}.png").read_bytes()[:24]
        assert struct.unpack(">II", head[16:24]) == locatebench.SIZE
        for left, top, right, bottom in (t["box"] for t in screen["present"]):
            assert 0 <= left < right <= 1600 and 0 <= top < bottom <= 900
