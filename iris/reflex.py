"""Fixed phrases that never need the model: exact commands map straight to a tool and its arguments.

A request is a reflex only when it matches one of these phrases exactly (after case, padding and the trailing '.'
'!' or '?' are normalised away); anything longer or different goes to the model as before. Only safe tools appear
here, so a reflex never skips a question -- and 'clock' gets its answer spoken in the user's language instead of
spending a model call on reading the time out loud."""

from __future__ import annotations

import ctypes
import re
from collections.abc import Callable
from typing import Any

_MEDIA = {
    "play_pause": ("pauze", "pauzeer", "pause", "play", "speel af", "afspelen",
                   "wiedergabe", "lecture", "reproducir"),
    "next": ("volgende", "volgend nummer", "next", "next song", "skip",
             "nächster", "nächstes lied", "suivant", "siguiente"),
    "previous": ("vorige", "vorig nummer", "previous", "previous song",
                 "vorheriger", "précédent", "anterior"),
    "volume_up": ("harder", "volume omhoog", "louder", "volume up", "lauter",
                  "plus fort", "más alto", "sube el volumen"),
    "volume_down": ("zachter", "volume omlaag", "quieter", "volume down", "leiser",
                    "moins fort", "más bajo", "baja el volumen"),
    "mute": ("dempen", "geluid uit", "mute", "stumm", "couper le son", "silenciar"),
}
_SCROLL = {
    "down": ("scroll naar beneden", "scroll omlaag", "naar beneden", "scroll down", "runterscrollen",
             "nach unten scrollen", "défile vers le bas", "desplázate hacia abajo"),
    "up": ("scroll naar boven", "scroll omhoog", "naar boven", "scroll up", "hochscrollen",
           "nach oben scrollen", "défile vers le haut", "desplázate hacia arriba"),
}
# The clock phrases per language. A fixed phrase knows its own language by construction, and short ones like
# "hoe laat is het" fall below the two-word threshold of the detector in iris.eval; answer() takes its lang from here.
_CLOCK = {"nl": ("hoe laat is het", "wat is de tijd"),
          "en": ("what time is it", "what's the time"),
          "de": ("wie spät ist es",),
          "fr": ("quelle heure est-il",),
          "es": ("qué hora es",)}

# phrase -> (tool, arguments); built once from the tables above so match() is a plain dict lookup.
_TABLE: dict[str, tuple[str, dict[str, str]]] = {}
_LANG_OF: dict[str, str] = {}  # normalised clock phrase -> its language code; only the clock answer needs it
for _key, _phrases in _MEDIA.items():
    for _phrase in _phrases:
        _TABLE[_phrase] = ("media_key", {"key": _key})
for _direction, _phrases in _SCROLL.items():
    for _phrase in _phrases:
        _TABLE[_phrase] = ("scroll", {"direction": _direction})
for _lang_code, _phrases in _CLOCK.items():
    for _phrase in _phrases:
        _TABLE[_phrase] = ("clock", {})
        _LANG_OF[_phrase] = _lang_code


def phrase_lang(text: str) -> str | None:
    """The language of a fixed clock phrase, or None when the text is not one; the table knows it by construction."""
    return _LANG_OF.get(_normalise(text))


def _normalise(text: str) -> str:
    """casefold; drop padding and a trailing '.', '!' or '?'; collapse inner runs of whitespace to one space."""
    return re.sub(r"\s+", " ", text.casefold().strip().rstrip(".!?").strip())


def match(text: str, foreground: Callable[[], str]) -> tuple[str, dict[str, str]] | None:
    """The (tool, arguments) for a fixed phrase, or None when the request is not one. `foreground` gives the title of
    the window in front and is only asked for a scroll, which has no target without it."""
    hit = _TABLE.get(_normalise(text))
    if hit is None:
        return None
    name, args = hit
    if name == "scroll":
        window = foreground()
        # an empty title means there is no window to scroll in: let the model figure out what was meant instead
        return (name, {**args, "window": window}) if window else None
    return name, dict(args)  # a fresh dict every time, so no caller can edit the table


_TIME = re.compile(r"\d{1,2}:\d{2}")  # the HH:MM inside the clock tool's result
_ANSWERS = {"nl": "Het is {t}.", "en": "It is {t}.", "de": "Es ist {t}.", "fr": "Il est {t}.", "es": "Son las {t}."}


def answer(name: str, result: str, lang: str) -> str:
    """What Iris says after running a reflex; "" for the tools she just runs (the user sees them happen on screen)."""
    if name != "clock":
        return ""
    found = _TIME.search(result)
    # without a time in the result there is nothing to say in any language: pass the tool's own words through
    return _ANSWERS.get(lang, _ANSWERS["en"]).format(t=found.group(0)) if found else result


def foreground_title() -> str:
    """The title of the window in front -- what a scroll reflex scrolls. "" when there is nothing to read."""
    user = ctypes.windll.user32
    get_foreground = user.GetForegroundWindow
    get_foreground.restype = ctypes.c_void_p  # an HWND is a pointer, not an int: never truncate it
    hwnd = get_foreground()
    if not hwnd:
        return ""
    length_of = user.GetWindowTextLengthW
    length_of.argtypes = [ctypes.c_void_p]
    length_of.restype = ctypes.c_int
    n = length_of(hwnd)
    if n <= 0:
        return ""  # a window without a title (or one that closed while we looked): nothing to scroll or name
    read_text = user.GetWindowTextW
    read_text.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar), ctypes.c_int]
    read_text.restype = ctypes.c_int
    buf: Any = ctypes.create_unicode_buffer(n + 1)
    got = read_text(hwnd, buf, n + 1)
    return buf.value if got else ""
