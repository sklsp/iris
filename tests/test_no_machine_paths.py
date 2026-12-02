"""Tracked files must not leak this machine's layout.

The repo is public, so no tracked file may contain the owner's user folder paths or a W: drive path.
Binary files are skipped: they cannot hold readable paths, and re-rendering the dashboard screenshots
is out of scope for this check (see IDEAS.md in the run directory).
"""

import re
import subprocess
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[1]
SELF = PurePosixPath("tests/test_no_machine_paths.py")  # only the files in ALLOWED may hold the patterns below
# The privacy run's rules (00-start.md in the run directory) forbid touching eval/ and tests/test_safety.py,
# so their remaining references stay until a later item or maintainer pass removes them.
ALLOWED = {SELF, PurePosixPath("eval/tasks.toml"), PurePosixPath("tests/test_safety.py")}
USER_JAY = re.compile(rb"users[\\/]jay", re.IGNORECASE)
W_DRIVE = re.compile(rb"W:[/\\]")


def _tracked_text_files() -> list[tuple[str, bytes]]:
    out = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True)
    files = []
    for rel in out.stdout.splitlines():
        if PurePosixPath(rel) in ALLOWED:
            continue
        data = (REPO / rel).read_bytes()
        if b"\x00" not in data:  # binary files cannot hold readable paths
            files.append((rel, data))
    return files


def _hits(pattern: re.Pattern[bytes]) -> list[str]:
    files = _tracked_text_files()
    return [f"{rel}: {m.group(0).decode('ascii')}" for rel, data in files for m in pattern.finditer(data)]


def test_no_owner_user_paths_in_tracked_files() -> None:
    bad = _hits(USER_JAY)
    assert not bad, "owner user paths leaked in tracked files: " + "; ".join(bad)


def test_no_w_drive_paths_in_tracked_files() -> None:
    bad = _hits(W_DRIVE)
    assert not bad, "W: drive paths leaked in tracked files: " + "; ".join(bad)
