"""Every command and environment variable named in docs/ must exist, so the docs cannot drift from the code."""

import re

import pytest

from iris.__main__ import SHORTCUT_NAME, STARTUP_NAMES
from tests.doc_text import ROOT, doc_text
from tests.test_commands_documented import _command_names

DOCS = sorted((ROOT / "docs").rglob("*.md"))
DOCS = sorted((ROOT / "docs").rglob("*.md"))

# The flag check covers every doc plus README.md, the way the command test sees both.
CHECK_DOCS = [*DOCS, ROOT / "README.md"]

# A word after `iris` is a command only when it starts with a letter: flags such as --voice are not commands.
WORD = r"([a-z][a-z0-9-]*)"


def _command_words(text):
    """Every `python -m iris <word>` and `iris <word>` the doc names in backticks or code blocks.

    Only a word that starts a backtick span, starts a code line, or follows `python -m ` counts: elsewhere an
    iris word is a path list (ruff check iris tests) or part of a longer name."""
    words: set[str] = set()
    for span in re.findall(r"`([^`\n]+)`", text):
        _add(words, span)
    for block in re.findall(r"```[^\n]*\n(.*?)```", text, flags=re.S):
        for line in block.splitlines():
            _add(words, line.lstrip())
    return words


def _add(words, chunk):
    """The command word of one backtick span or code line, if it names a command."""
    match = re.match(r"iris\s+" + WORD, chunk)
    if match:
        words.add(match.group(1))
    match = re.search(r"python\s+-m\s+iris\s+" + WORD, chunk)
    if match:
        words.add(match.group(1))


def _env_names(text):
    """Every IRIS_* name the doc names."""
    return set(re.findall(r"IRIS_[A-Z0-9_]*[A-Z0-9]", text))


def _flag_words(text):
    """Every `--flag` a doc puts after an iris command, found the way _command_words finds commands.

    Inside fenced code blocks the text after a # comment marker is ignored, so commented-out flags do not count."""
    flags: set[str] = set()
    for span in re.findall(r"`([^`\n]+)`", text):
        _add_flags(flags, span, block=False)
    for block in re.findall(r"```[^\n]*\n(.*?)```", text, flags=re.S):
        for line in block.splitlines():
            _add_flags(flags, line.lstrip(), block=True)
    return flags


def _add_flags(flags, chunk, block):
    """The `--flag` words of one span or code line that follow an iris command."""
    if block:
        chunk = chunk.split("#", 1)[0]
    # `iris` as a word of its own: at the start, after a space (`python -m iris`) or after a path (`.venv\Scripts\iris`),
    # with or without a command after it, so top-level flags such as `iris --voice` count too
    match = re.search(r"(?:^|[\s\\/])iris(?:\.exe)?(?=\s|$)", chunk)
    if match:
        flags.update(re.findall(r"--[a-z0-9][a-z0-9-]*", chunk[match.end():]))


def test_flag_words_find_flags_after_iris_commands():
    """The collector itself, so the doc check cannot pass by finding nothing; a code line that only comments an
    iris command is not collected."""
    text = (
        "`iris doctor --json`\n"
        "```\n"
        "iris config set --port 8765\n"
        "# iris skill run --gone\n"
        "```\n"
        "`python -m iris eval --repeat 2`\n"
        "```\n"
        ".venv\\Scripts\\iris --voice   # top-level flag after a path\n"
        "pythonw -m iris app --background\n"
        "uv pip install --python %USERPROFILE%\\.iris\\venv\n"
        "```"
    )
    assert _flag_words(text) == {"--json", "--port", "--repeat", "--voice", "--background"}


def _iris_source():
    """All of iris/ as one string: a variable named in the docs must appear somewhere in it."""
    return "".join(path.read_text(encoding="utf-8") for path in (ROOT / "iris").rglob("*.py"))


def test_the_docs_are_there():
    assert DOCS, "docs/ has no markdown files to check"


@pytest.mark.parametrize("doc", DOCS, ids=lambda doc: doc.name)
def test_every_command_it_names_is_a_real_command(doc):
    words = _command_words(doc.read_text(encoding="utf-8"))
    missing = sorted(word for word in words if word not in _command_names())
    assert not missing, f"{doc.name} names these commands that iris/__main__.py does not have: " + ", ".join(missing)


@pytest.mark.parametrize("doc", DOCS, ids=lambda doc: doc.name)
def test_every_environment_variable_it_names_is_in_the_code(doc):
    source = _iris_source()
    missing = sorted(name for name in _env_names(doc.read_text(encoding="utf-8")) if name not in source)
    assert not missing, f"{doc.name} names these environment variables missing from iris/: " + ", ".join(missing)


@pytest.mark.parametrize("doc", CHECK_DOCS, ids=lambda doc: doc.name)
def test_every_flag_it_names_after_an_iris_command_is_in_the_code(doc):
    source = _iris_source()
    missing = sorted(flag for flag in _flag_words(doc.read_text(encoding="utf-8")) if flag not in source)
    joined = ", ".join(missing)
    assert not missing, f"{doc.name} names these flags after an iris command that are missing from iris/: " + joined


def test_readme_and_voice_doc_name_the_launcher_files():
    """README.md and docs/voice.md name the files `iris startup on` and `iris shortcut` write, so a rename in
    iris/__main__.py fails here until the docs follow."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    voice = (ROOT / "docs" / "voice.md").read_text(encoding="utf-8")
    for name, text in (("README.md", readme), ("docs/voice.md", voice)):
        assert STARTUP_NAMES[0] in text, f"{name} does not name {STARTUP_NAMES[0]}, the file `iris startup on` writes"
        assert SHORTCUT_NAME in text, f"{name} does not name {SHORTCUT_NAME}, the file `iris shortcut` writes"


def test_no_doc_names_the_old_cmd_launcher():
    """README.md and docs/*.md never mention Iris.cmd; CHANGELOG.md is history and stays out of this check."""
    assert "Iris.cmd" not in doc_text()
