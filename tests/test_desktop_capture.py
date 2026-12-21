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

    def ReleaseDC(self, hwnd, dc):
        self.calls.append(("ReleaseDC", hwnd, dc))
        return 1


class _FakeGdi32:
    """Answers the gdi32 half like GDI does: a blit lands in the bitmap selected into the memory DC at that moment,
    and GetDIBits gives that bitmap's pixels only while it is out of every DC. So a capture that forgets to select
    its bitmap reads back black, as it did on a real screen before the review fix."""

    def __init__(self, calls):
        self.calls = calls
        self.blit_ok = True
        self.dib_ok = True
        self.bitmap_ok = True  # blit_ok / dib_ok / bitmap_ok let a test fail exactly one step
        self.selected = 44  # the memory DC's default 1x1 bitmap
        self.drawn = False

    def CreateCompatibleDC(self, dc):
        self.calls.append(("gdi.CreateCompatibleDC", dc))
        return 22

    def DeleteDC(self, dc):
        self.calls.append(("gdi.DeleteDC", dc))
        return 1

    def CreateCompatibleBitmap(self, dc, w, h):
        self.calls.append(("gdi.CreateCompatibleBitmap", dc, w, h))
        return 33 if self.bitmap_ok else 0

    def SelectObject(self, dc, obj):
        self.calls.append(("gdi.SelectObject", dc, obj))
        old, self.selected = self.selected, obj
        return old

    def SetStretchBltMode(self, dc, mode):
        self.calls.append(("gdi.SetStretchBltMode", dc, mode))
        return 1

    def StretchBlt(self, *args):
        self.calls.append(("gdi.StretchBlt", *args))
        if self.blit_ok and self.selected == 33:
            self.drawn = True
        return 1 if self.blit_ok else 0

    def GetDIBits(self, dc, bmp, start, count, buf, info, usage):
        self.calls.append(("gdi.GetDIBits", count))
        if not self.dib_ok or self.selected == bmp:
            return 0  # GDI refuses a bitmap that is still selected into a DC
        if self.drawn:
            for i in range(len(buf)):
                buf[i] = i % 251  # a deterministic pattern; the encoder test checks what happens to pixels
        return count

    def DeleteObject(self, obj):
        self.calls.append(("gdi.DeleteObject", obj))
        return 1


class _FakeWindll:
    def __init__(self, user32, gdi32):
        self.user32, self.gdi32 = user32, gdi32


def _pixels(png: bytes) -> bytes:
    """The raw rows of a capture's PNG, filter bytes included."""
    return zlib.decompress(b"".join(data for tag, data in _chunks(png) if tag == b"IDAT"))


def test_capture_blits_the_area_and_encodes_what_getdibits_filled(monkeypatch):
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(desktop, "windll", _FakeWindll(_FakeUser32(calls), _FakeGdi32(calls)))

    png = desktop._capture((10, 20, 3, 2))

    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", _chunks(png)[0][1][:8])
    assert (width, height) == (3, 2)  # small enough area: captured at full size, no scaling
    # the first pixel's BGRA bytes were 0, 1, 2, 3: red 2, green 1, blue 0, so not the black of an empty bitmap
    assert _pixels(png)[:4] == b"\x00\x02\x01\x00"
    assert calls == [
        ("GetDC", 0),
        ("gdi.CreateCompatibleDC", 11),
        ("gdi.CreateCompatibleBitmap", 11, 3, 2),
        ("gdi.SelectObject", 22, 33),  # the blit must land in our bitmap...
        ("gdi.SetStretchBltMode", 22, 4),  # HALFTONE
        ("gdi.StretchBlt", 22, 0, 0, 3, 2, 11, 10, 20, 3, 2, 0x00CC0020),  # SRCCOPY of the asked-for area
        ("gdi.SelectObject", 22, 44),  # ...and leave the DC before GetDIBits reads it
        ("gdi.GetDIBits", 2),
        ("gdi.DeleteObject", 33),  # everything taken is given back
        ("gdi.DeleteDC", 22),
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
    assert "gdi.GetDIBits" not in names and names[-3:] == ["gdi.DeleteObject", "gdi.DeleteDC", "ReleaseDC"]
    assert g.selected == 44  # the DC got its own bitmap back

    g.blit_ok, g.dib_ok = True, False  # GetDIBits itself failed: the same clean-up applies
    del calls[:]
    assert desktop._capture((0, 0, 4, 4)) == b""
    names = [c[0] for c in calls]
    assert "gdi.GetDIBits" in names and names[-3:] == ["gdi.DeleteObject", "gdi.DeleteDC", "ReleaseDC"]

    g.bitmap_ok = False  # the bitmap was never made, so only the DC taken before it goes back
    del calls[:]
    assert desktop._capture((0, 0, 4, 4)) == b""
    names = [c[0] for c in calls]
    assert "gdi.StretchBlt" not in names and names[-2:] == ["gdi.DeleteDC", "ReleaseDC"]
    assert "gdi.DeleteObject" not in names  # there is no bitmap to delete, and nothing may be freed twice


def test_capture_puts_the_dc_bitmap_back_when_the_blit_raises(monkeypatch):
    calls: list[tuple[object, ...]] = []
    u, g = _FakeUser32(calls), _FakeGdi32(calls)

    def boom(*args):
        raise OSError("blit")

    monkeypatch.setattr(g, "StretchBlt", boom)
    monkeypatch.setattr(desktop, "windll", _FakeWindll(u, g))
    assert desktop._capture((0, 0, 4, 4)) == b""
    assert g.selected == 44 and [c[0] for c in calls][-3:] == ["gdi.DeleteObject", "gdi.DeleteDC", "ReleaseDC"]


def test_capture_gives_the_screen_dc_back_when_no_memory_dc_can_be_made(monkeypatch):
    calls: list[tuple[object, ...]] = []
    u, g = _FakeUser32(calls), _FakeGdi32(calls)
    def no_dc(dc):
        calls.append(("gdi.CreateCompatibleDC", dc))
        return 0

    monkeypatch.setattr(g, "CreateCompatibleDC", no_dc)
    monkeypatch.setattr(desktop, "windll", _FakeWindll(u, g))
    assert desktop._capture((0, 0, 4, 4)) == b""
    assert calls == [("GetDC", 0), ("gdi.CreateCompatibleDC", 11), ("ReleaseDC", 0, 11)]
