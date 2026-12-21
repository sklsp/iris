"""Tests for the PNG encoder and the GDI screen capture in iris.desktop.

The encoder is checked byte by byte; _capture is driven through a fake windll, so these run anywhere without
touching a real screen, the same "Fakes only" convention as test_desktop.py."""

import struct
import zlib
from io import BytesIO

import pytest

from iris import desktop


def _chunks(png: bytes) -> list[tuple[bytes, bytes]]:
    """The (tag, data) of every chunk in a PNG, in order; raises on a broken file."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG at all"
    out, i = [], 8
    while i < len(png):
        (size,) = struct.unpack(">I", png[i:i + 4])
        tag, data = png[i + 4:i + 8], png[i + 8:i + 8 + size]
        assert struct.unpack(">I", png[i + 8 + size:i + 12 + size])[0] == zlib.crc32(tag + data), f"bad crc on {tag!r}"
        out.append((tag, data))
        i += 12 + size
    return out


def test_png_encodes_the_two_by_one_image_byte_for_byte():
    bgra = bytes([0, 0, 255, 255, 255, 0, 0, 255])  # two pixels: red then blue, fully opaque (BGRA order)
    chunks = _chunks(desktop._png(2, 1, bgra))
    assert [tag for tag, _ in chunks] == [b"IHDR", b"IDAT", b"IEND"]
    width, height, depth, colour, comp, filt, interlace = struct.unpack(">IIBBBBB", chunks[0][1])
    assert (width, height, depth, colour) == (2, 1, 8, 2) and not (comp or filt or interlace)
    raw = zlib.decompress(chunks[1][1])
    assert raw == b"\x00\xff\x00\x00\x00\x00\xff"  # filter byte none, then the red and blue pixels as RGB


def test_pillow_accepts_what_the_encoder_makes():
    pytest.importorskip("PIL")
    from PIL import Image

    png = desktop._png(3, 2, bytes([i * 8 % 256 for i in range(3 * 2 * 4)]))
    with Image.open(BytesIO(png)) as img:
        assert img.size == (3, 2) and img.mode == "RGB"
        img.verify()  # Pillow reads every chunk; a broken file raises here


class _FakeUser32:
    """Answers the user32 half of the capture; records into the shared calls list under plain names."""

    def __init__(self, calls):
        self.calls = calls
        self.screen_ok = True

    def GetDC(self, hwnd):
        self.calls.append(("GetDC", hwnd))
        return 11 if self.screen_ok else 0

    def CreateCompatibleDC(self, dc):
        self.calls.append(("CreateCompatibleDC", dc))
        return 22

    def DeleteDC(self, dc):
        self.calls.append(("DeleteDC", dc))
        return 1

    def ReleaseDC(self, hwnd, dc):
        self.calls.append(("ReleaseDC", hwnd, dc))
        return 1


class _FakeGdi32:
    """Answers the gdi32 half; records under "gdi." names so the tests pin down which DLL each call goes to."""

    def __init__(self, calls):
        self.calls = calls
        self.blit_ok = True
        self.dib_ok = True
        self.bitmap_ok = True  # blit_ok / dib_ok / bitmap_ok let a test fail exactly one step

    def CreateCompatibleDC(self, dc):  # only reached where user32 hides the DC calls
        self.calls.append(("gdi.CreateCompatibleDC", dc))
        return 22

    def DeleteDC(self, dc):
        self.calls.append(("gdi.DeleteDC", dc))
        return 1

    def CreateCompatibleBitmap(self, dc, w, h):
        self.calls.append(("gdi.CreateCompatibleBitmap", dc, w, h))
        return 33 if self.bitmap_ok else 0

    def SetStretchBltMode(self, dc, mode):
        self.calls.append(("gdi.SetStretchBltMode", dc, mode))
        return 1

    def StretchBlt(self, *args):
        self.calls.append(("gdi.StretchBlt", *args))
        return 1 if self.blit_ok else 0

    def GetDIBits(self, dc, bmp, start, count, buf, info, usage):
        self.calls.append(("gdi.GetDIBits", count))
        if not self.dib_ok:
            return 0
        for i in range(len(buf)):
            buf[i] = i % 251  # a deterministic pattern; the encoder test checks what happens to pixels
        return count

    def DeleteObject(self, obj):
        self.calls.append(("gdi.DeleteObject", obj))
        return 1


class _FakeWindll:
    def __init__(self, user32, gdi32):
        self.user32, self.gdi32 = user32, gdi32


def test_capture_blits_the_area_and_encodes_what_getdibits_filled(monkeypatch):
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(desktop, "windll", _FakeWindll(_FakeUser32(calls), _FakeGdi32(calls)))

    png = desktop._capture((10, 20, 3, 2))

    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", _chunks(png)[0][1][:8])
    assert (width, height) == (3, 2)  # small enough area: captured at full size, no scaling
    assert calls == [
        ("GetDC", 0),
        ("CreateCompatibleDC", 11),  # on a normal Windows the memory DC is created by user32...
        ("gdi.CreateCompatibleBitmap", 11, 3, 2),  # ...but every drawing call goes to gdi32
        ("gdi.SetStretchBltMode", 22, 4),  # HALFTONE
        ("gdi.StretchBlt", 22, 0, 0, 3, 2, 11, 10, 20, 3, 2, 0x00CC0020),  # SRCCOPY of the asked-for area
        ("gdi.GetDIBits", 2),
        ("gdi.DeleteObject", 33),  # everything taken is given back
        ("DeleteDC", 22),
        ("ReleaseDC", 0, 11),
    ]


def test_capture_asks_stretchblt_for_the_scaled_size(monkeypatch):
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(desktop, "windll", _FakeWindll(_FakeUser32(calls), _FakeGdi32(calls)))

    assert desktop._capture((0, 0, 3200, 1600))[:8] == b"\x89PNG\r\n\x1a\n"
    # Twice as big in both directions: the bitmap and the blit destination are scaled to 1600 x 800.
    assert ("gdi.CreateCompatibleBitmap", 11, 1600, 800) in calls
    assert ("gdi.StretchBlt", 22, 0, 0, 1600, 800, 11, 0, 0, 3200, 1600, 0x00CC0020) in calls

    del calls[:]
    assert desktop._capture((0, 0, 100, 50))[:8] == b"\x89PNG\r\n\x1a\n"
    # Small area: the factor stays at 1.0, so StretchBlt gets the full size.
    assert ("gdi.StretchBlt", 22, 0, 0, 100, 50, 11, 0, 0, 100, 50, 0x00CC0020) in calls


def test_capture_scales_a_big_area_down_to_1600_pixels(monkeypatch):
    calls: list[tuple[object, ...]] = []
    gdi = _FakeGdi32(calls)
    gdi.dib_ok = False  # stop before the big buffer is read; the bitmap size is already on record
    monkeypatch.setattr(desktop, "windll", _FakeWindll(_FakeUser32(calls), gdi))

    assert desktop._capture((0, 0, 3200, 1800)) == b""  # a failed GetDIBits fails the capture...
    assert ("gdi.CreateCompatibleBitmap", 11, 1600, 900) in calls  # ...but the bitmap was made at the scaled size


def test_capture_takes_the_dc_calls_from_whichever_dll_has_them(monkeypatch):
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(desktop, "windll", _FakeWindll(_FakeUser32(calls), _FakeGdi32(calls)))
    monkeypatch.delattr(_FakeUser32, "CreateCompatibleDC")  # some machines hide the DC calls in user32...
    monkeypatch.delattr(_FakeUser32, "DeleteDC")

    assert desktop._capture((0, 0, 4, 4)).startswith(b"\x89PNG\r\n\x1a\n")
    assert ("gdi.CreateCompatibleDC", 11) in calls  # ...so gdi32 answered instead


def test_capture_gives_nothing_when_any_step_fails(monkeypatch):
    u, g = _FakeUser32([]), _FakeGdi32([])
    monkeypatch.setattr(desktop, "windll", _FakeWindll(u, g))

    u.screen_ok = False  # no screen DC: nothing taken, so nothing to give back either
    assert desktop._capture((0, 0, 4, 4)) == b""
    assert u.calls == [("GetDC", 0)]

    calls: list[tuple[object, ...]] = []
    u, g = _FakeUser32(calls), _FakeGdi32(calls)
    monkeypatch.setattr(desktop, "windll", _FakeWindll(u, g))
    g.blit_ok = False  # the blit failed: no pixels were read, but what was taken is still given back
    assert desktop._capture((0, 0, 4, 4)) == b""
    names = [c[0] for c in calls]
    assert "gdi.GetDIBits" not in names and names[-3:] == ["gdi.DeleteObject", "DeleteDC", "ReleaseDC"]

    g.blit_ok, g.dib_ok = True, False  # GetDIBits itself failed: the same clean-up applies
    del calls[:]
    assert desktop._capture((0, 0, 4, 4)) == b""
    names = [c[0] for c in calls]
    assert "gdi.GetDIBits" in names and names[-3:] == ["gdi.DeleteObject", "DeleteDC", "ReleaseDC"]

    g.bitmap_ok = False  # the bitmap was never made, so only the DC taken before it goes back
    del calls[:]
    assert desktop._capture((0, 0, 4, 4)) == b""
    names = [c[0] for c in calls]
    assert "gdi.StretchBlt" not in names and names[-2:] == ["DeleteDC", "ReleaseDC"]
    assert "gdi.DeleteObject" not in names  # there is no bitmap to delete, and nothing may be freed twice
