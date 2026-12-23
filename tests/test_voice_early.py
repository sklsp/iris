"""A reflex ends _record early: at the first pause of EARLY_SECONDS (0.5 s) the words so far are transcribed once,
and a fixed command runs straight away; anything else keeps recording to the normal full silence."""

import queue
import threading
from typing import Any, cast

import pytest

from iris.overlay import Overlay
from iris.voice import FRAME, SilenceDetector, Speaker, VoiceSession

np = pytest.importorskip("numpy")  # synthetic-audio tests need real numpy; CI installs only [dev]

VOICE = np.full(FRAME, 0.5, dtype="float32")  # above the speech threshold: starts a silence run when it ends
SILENCE = np.zeros(FRAME, dtype="float32")  # one frame is 80 ms; seven of them are the first pause past EARLY_SECONDS


def test_silent_seconds_counts_the_run_after_speech():
    det = SilenceDetector(silence_seconds=1.8)
    assert det.silent_seconds == 0.0  # quiet before anyone spoke is not a pause yet

    for _ in range(4):  # silence with no speech behind it still reads as no pause at all
        det.feed(SILENCE)
    assert det.silent_seconds == 0.0

    det.feed(VOICE)
    assert det.silent_seconds == 0.0  # the run starts from zero once speech ends

    for _ in range(4):  # four frames of 80 ms: a real pause, but below EARLY_SECONDS (0.5 s)
        det.feed(SILENCE)
    assert det.silent_seconds == pytest.approx(0.32)

    for _ in range(3):  # three more pass the EARLY_SECONDS line
        det.feed(SILENCE)
    assert det.silent_seconds == pytest.approx(0.56)


def _session(monkeypatch, transcripts: list[str], frames: list[Any]):
    """A VoiceSession without mic or Whisper that records from `frames`; each _transcribe pops a transcript.

    Frames are typed as Any because numpy arrives here via importorskip, which mypy cannot read as the module."""
    session = VoiceSession.__new__(VoiceSession)  # no mic, no wake word, no Whisper
    calls: list[int] = []

    def fake_transcribe(audio):
        assert transcripts, "more transcriptions than the test planned for"
        calls.append(len(audio))
        return transcripts.pop(0)

    sent: list[tuple[Any, ...]] = []
    heard: list[str] = []

    class _Overlay:
        def send(self, *args):
            sent.append(args)

    class _Speaker:
        def heard(self, text):
            heard.append(text)

    session.cancelled = threading.Event()
    monkeypatch.setattr(session, "_transcribe", fake_transcribe)  # instance attribute shadows the method
    session._frames = queue.Queue()
    for frame in frames:  # the fake mic serves exactly these; a bug shows up as SystemExit after ~10 s of waiting
        session._frames.put(frame)
    session.silence_seconds = 1.8  # SILENCE_SECONDS: without an early end, silence stops it only after that long
    session.vad_threshold = 0.01
    session.max_record_seconds = 30
    session.overlay = cast(Overlay, _Overlay())
    session.speaker = cast(Speaker, _Speaker())
    return session, calls, sent, heard


def test_a_reflex_at_the_first_pause_ends_the_recording_early(monkeypatch):
    frames = [VOICE] + [SILENCE] * 7  # one spoken frame, then the first pause past EARLY_SECONDS
    session, calls, sent, heard = _session(monkeypatch, ["pauze"], frames)

    assert session._record([]) == "pauze"  # the fixed command comes back as text to run straight away
    assert calls == [8 * FRAME]  # one transcription of speech + 7 silent frames -- not the 23 for the full 1.8 s,
    assert sent == [("heard", "pauze")]  # and the shared finish steps ran once, on that early text
    assert heard == ["pauze"]
    assert session._frames.empty()  # no second read: the recording ended at that frame


def test_a_pause_that_is_not_a_reflex_keeps_recording_to_the_full_silence(monkeypatch):
    frames = [VOICE] + [SILENCE] * 23  # "pauze de muziek" is not a fixed phrase, so recording carries on
    session, calls, _sent, _heard = _session(monkeypatch, ["pauze de muziek", "en morgen?"], frames)

    assert session._record([]) == "en morgen?"  # the transcript of the whole utterance ends it
    assert calls[0] == 8 * FRAME  # one early transcription at the pause past EARLY_SECONDS...
    assert calls[1] == 24 * FRAME  # ...then the normal end over speech + all 23 silent frames: two in total


def test_two_pauses_give_two_early_transcriptions(monkeypatch):
    frames = [VOICE, *[SILENCE] * 7, VOICE, *[SILENCE] * 23]  # a pause, more speech, then the final silence
    session, calls, _sent, _heard = _session(monkeypatch, ["nee", "misschien", "en morgen?"], frames)

    assert session._record([]) == "en morgen?"
    assert calls[0] == 8 * FRAME  # first pause: one early transcription over speech + 7 silent frames...
    assert calls[1] == 16 * FRAME  # second pause: one more, over both bursts and their silences...
    assert calls[2] == 32 * FRAME  # ...and the normal end. Two pauses meant two early transcriptions, not zero


def test_cancel_during_the_early_transcription_returns_nothing(monkeypatch):
    session = VoiceSession.__new__(VoiceSession)  # no mic, no wake word, no Whisper
    calls: list[int] = []

    def fake_transcribe(audio):
        calls.append(len(audio))
        session.cancelled.set()  # the user cancelled while Whisper was busy with this pause
        return "pauze"

    sent: list[tuple[Any, ...]] = []

    class _Overlay:
        def send(self, *args):
            sent.append(args)

    session.cancelled = threading.Event()
    monkeypatch.setattr(session, "_transcribe", fake_transcribe)  # instance attribute shadows the method
    session._frames = queue.Queue()
    for frame in [VOICE] + [SILENCE] * 7:  # a pause long enough to trigger the early transcription
        session._frames.put(frame)
    session.silence_seconds = 1.8
    session.vad_threshold = 0.01
    session.max_record_seconds = 30
    session.overlay = cast(Overlay, _Overlay())

    assert session._record([]) == ""  # the cancel wins: no transcript, nothing to run
    assert calls == [8 * FRAME]  # exactly one transcription happened before it was noticed
    assert sent == []  # and none of the heard/finish steps ran for text that is no longer wanted


def test_a_non_reflex_pause_notifies_on_pause_once_and_recording_goes_on(monkeypatch):
    frames = [VOICE] + [SILENCE] * 23
    session, calls, _sent, _heard = _session(monkeypatch, ["pauze de muziek", "en morgen?"], frames)
    pauses: list[str] = []
    session.on_pause = pauses.append  # main sets this to Agent.prefetch

    assert session._record([]) == "en morgen?"  # the recording still ends on the full transcript
    assert pauses == ["pauze de muziek"]  # one notification, with exactly the words heard at that pause
    assert calls[0] == 8 * FRAME and calls[1] == 24 * FRAME  # both transcriptions of the plain path still ran


def test_a_reflex_pause_never_notifies_on_pause(monkeypatch):
    frames = [VOICE] + [SILENCE] * 7
    session, _calls, _sent, _heard = _session(monkeypatch, ["pauze"], frames)
    pauses: list[str] = []
    session.on_pause = pauses.append

    assert session._record([]) == "pauze"  # the fixed command runs at once...
    assert pauses == []  # ...so there is nothing left to give the model early


def test_an_empty_early_transcription_never_notifies_on_pause(monkeypatch):
    frames = [VOICE] + [SILENCE] * 23
    session, _calls, _sent, _heard = _session(monkeypatch, ["", "later words"], frames)
    pauses: list[str] = []
    session.on_pause = pauses.append

    assert session._record([]) == "later words"
    assert pauses == []  # nothing was heard at the pause, so there are no words to prefetch for
