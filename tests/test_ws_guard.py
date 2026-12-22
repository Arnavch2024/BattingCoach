"""Tests for ws_guard: real client IPs, connection caps and oversized-frame refusal."""
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ws_guard  # noqa: E402
from ws_guard import ConnectionLimiter, check_frame_header, client_ip  # noqa: E402


# ── client_ip ───────────────────────────────────────────────────────────────────────
def test_direct_public_peer_ignores_spoofed_forwarded_header():
    # A client talking to us directly can write anything in X-Forwarded-For.
    assert client_ip({"x-forwarded-for": "9.9.9.9"}, "8.8.4.4", 1) == "8.8.4.4"


def test_private_proxy_peer_uses_the_entry_the_proxy_appended():
    assert client_ip({"x-forwarded-for": "198.51.100.4"}, "100.100.0.5", 1) == "198.51.100.4"


def test_client_supplied_prefix_cannot_choose_the_identity():
    # attacker sent "1.1.1.1"; the proxy appended the address it really saw.
    headers = {"x-forwarded-for": "1.1.1.1, 198.51.100.4"}
    assert client_ip(headers, "10.0.0.8", 1) == "198.51.100.4"


def test_two_trusted_hops():
    headers = {"x-forwarded-for": "evil, 198.51.100.4, 10.1.1.1"}
    assert client_ip(headers, "10.0.0.8", 2) == "198.51.100.4"


def test_local_dev_without_proxy_uses_the_peer():
    assert client_ip({}, "127.0.0.1", 1) == "127.0.0.1"
    assert ws_guard.is_loopback(client_ip({}, "127.0.0.1", 1))


def test_garbage_forwarded_header_falls_back_to_peer():
    assert client_ip({"x-forwarded-for": "not-an-ip"}, "10.0.0.8", 1) == "10.0.0.8"
    assert client_ip({"x-forwarded-for": ""}, "10.0.0.8", 1) == "10.0.0.8"


def test_zero_trusted_hops_never_reads_the_header():
    assert client_ip({"x-forwarded-for": "198.51.100.4"}, "10.0.0.8", 0) == "10.0.0.8"


def test_missing_peer_is_unknown_not_a_crash():
    assert client_ip({}, None, 1) == "unknown"
    assert client_ip({}, "garbage", 1) == "unknown"


def test_ipv6_is_normalised():
    assert client_ip({"x-forwarded-for": "2001:db8::1"}, "fd00::1", 1) == "2001:db8::1"


# ── ConnectionLimiter ───────────────────────────────────────────────────────────────
def test_per_ip_cap_and_release():
    lim = ConnectionLimiter(max_total=10, max_per_ip=2)
    assert lim.acquire("a") is None
    assert lim.acquire("a") is None
    assert lim.acquire("a") == "too_many_connections"
    assert lim.acquire("b") is None            # another user is unaffected
    lim.release("a")
    assert lim.acquire("a") is None


def test_total_cap_is_enforced_across_ips():
    lim = ConnectionLimiter(max_total=2, max_per_ip=5)
    assert lim.acquire("a") is None
    assert lim.acquire("b") is None
    assert lim.acquire("c") == "server_busy"
    assert lim.active == 2


def test_release_is_idempotent_and_never_goes_negative():
    lim = ConnectionLimiter(max_total=5, max_per_ip=2)
    lim.release("never-seen")
    assert lim.acquire("a") is None
    lim.release("a")
    lim.release("a")                           # double release must not free someone else's slot
    assert lim.active == 0
    assert lim.acquire("a") is None and lim.acquire("a") is None
    assert lim.acquire("a") == "too_many_connections"


# ── check_frame_header ──────────────────────────────────────────────────────────────
def _jpeg(w, h):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (120, 120, 120)).save(buf, "JPEG", quality=30)
    return buf.getvalue()


def test_normal_frame_passes():
    assert check_frame_header(_jpeg(320, 240)) == (320, 240)


def test_huge_dimensions_are_refused_without_decoding():
    big = _jpeg(5000, 100)                     # cheap to build, but too wide
    with pytest.raises(ValueError, match="too large"):
        check_frame_header(big)


def test_pixel_budget_is_enforced():
    with pytest.raises(ValueError, match="too large"):
        check_frame_header(_jpeg(3000, 3000), max_side=4096, max_pixels=8_000_000)


def test_jpeg_claiming_huge_dimensions_is_refused():
    # A real small JPEG whose frame header is rewritten to 60000x60000: the decompression-bomb shape.
    data = bytearray(_jpeg(64, 48))
    i = bytes(data).index(b"\xff\xc0")                 # baseline SOF0
    data[i + 5:i + 7] = (60000).to_bytes(2, "big")       # height
    data[i + 7:i + 9] = (60000).to_bytes(2, "big")       # width
    with pytest.raises(ValueError, match="too large"):
        check_frame_header(bytes(data))


def test_progressive_jpeg_and_png_are_measured():
    from PIL import Image
    for fmt, kwargs in (("JPEG", {"progressive": True}), ("PNG", {})):
        buf = io.BytesIO()
        Image.new("RGB", (200, 100), (9, 9, 9)).save(buf, fmt, **kwargs)
        assert check_frame_header(buf.getvalue()) == (200, 100)


def test_truncated_or_unsupported_formats_are_refused():
    good = _jpeg(64, 48)
    for blob in (good[:6], good[:2], b"GIF89a" + b"\x00" * 20, b"RIFF\x00\x00\x00\x00WEBPVP8 "):
        with pytest.raises(ValueError, match="unreadable"):
            check_frame_header(blob)


def test_header_check_never_goes_through_pil_open():
    # PIL.Image.open is patched by ultralytics to pip-install on failure; we must not call it.
    import PIL.Image
    real = PIL.Image.open
    PIL.Image.open = lambda *a, **k: (_ for _ in ()).throw(AssertionError("PIL.Image.open was called"))
    try:
        check_frame_header(_jpeg(32, 32))
        with pytest.raises(ValueError):
            check_frame_header(b"garbage")
    finally:
        PIL.Image.open = real


def test_garbage_bytes_are_refused():
    with pytest.raises(ValueError, match="unreadable"):
        check_frame_header(b"\x00\x01definitely not an image")
    with pytest.raises(ValueError):
        check_frame_header(b"")


def test_a_tiny_file_claiming_huge_dimensions_is_refused():
    # PNG header declaring 60000x60000 with no pixel data: the decompression-bomb shape.
    import struct, zlib
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 60000, 60000, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")
    assert len(png) < 100
    with pytest.raises(ValueError):
        check_frame_header(png)
