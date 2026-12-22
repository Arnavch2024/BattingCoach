"""Connection guards for the live-coaching WebSocket (and real client IPs for HTTP).

Kept free of heavy imports (no torch / cv2 / mediapipe) so it can be unit tested on its own.

Why this exists
---------------
* ``/ws`` is open to any allowed origin and every connection costs real CPU (pose + a
  VideoMAE pass every ~1 s), so one client opening many sockets could starve everyone.
* Behind the Azure Container Apps ingress ``request.client.host`` is the proxy, not the
  user, so per-IP limits keyed on it would treat every user as one.  ``client_ip`` recovers
  the real address from ``X-Forwarded-For`` but ONLY when the TCP peer is itself a
  non-public address (i.e. our proxy), and only trusts the entry the proxy appended.
* A tiny JPEG can claim huge dimensions; decoding it allocates gigabytes.  The header is
  checked before any decode.

Every limit is an environment variable so it can be tuned without a code change.
"""
from __future__ import annotations

import ipaddress
import os
import threading
from typing import Dict, Mapping, Optional, Tuple


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


# Per-replica capacity (the app is 2 vCPU; more users are served by scaling out replicas).
WS_MAX_CONNECTIONS = _env_int("WS_MAX_CONNECTIONS", 6)
WS_MAX_PER_IP = _env_int("WS_MAX_CONNECTIONS_PER_IP", 3)
WS_MAX_SESSION_SECONDS = _env_int("WS_MAX_SESSION_SECONDS", 3600, 30)
WS_IDLE_TIMEOUT_SECONDS = _env_int("WS_IDLE_TIMEOUT_SECONDS", 30, 5)
WS_MAX_MESSAGE_BYTES = _env_int("WS_MAX_MESSAGE_BYTES", 1_000_000, 10_000)
WS_MAX_FRAME_SIDE = _env_int("WS_MAX_FRAME_SIDE", 4096, 64)
WS_MAX_FRAME_PIXELS = _env_int("WS_MAX_FRAME_PIXELS", 8_000_000, 10_000)
WS_MAX_BAD_FRAMES = _env_int("WS_MAX_BAD_FRAMES", 10)
TRUSTED_PROXY_HOPS = _env_int("TRUSTED_PROXY_HOPS", 1, 0)

# Close codes (RFC 6455 + the registered 1013).
CLOSE_POLICY = 1008          # policy violation (idle, too many bad frames)
CLOSE_GOING_AWAY = 1001      # session time limit reached; client may reconnect
CLOSE_TOO_BIG = 1009
CLOSE_TRY_LATER = 1013       # capacity; client should back off


def _parse_ip(value: str) -> Optional[ipaddress._BaseAddress]:
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None


def client_ip(headers: Mapping[str, str], peer: Optional[str], trusted_hops: Optional[int] = None) -> str:
    """The address of the real client.

    ``X-Forwarded-For`` is attacker-controlled up to the point our own proxy appends to it,
    so it is honoured only when the TCP peer is not a public address (our ingress), and then
    only the entry ``trusted_hops`` from the right (the one our proxy wrote) is used.
    Anything unparsable falls back to the peer.
    """
    hops = TRUSTED_PROXY_HOPS if trusted_hops is None else trusted_hops
    peer_ip = _parse_ip(peer or "")
    if peer_ip is None:
        return "unknown"
    if hops <= 0 or peer_ip.is_global:
        return str(peer_ip)
    xff = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For") or ""
    parts = [p.strip() for p in xff.split(",") if p.strip()]
    if len(parts) < hops:
        return str(peer_ip)
    candidate = _parse_ip(parts[-hops])
    return str(candidate) if candidate is not None else str(peer_ip)


def is_loopback(ip: str) -> bool:
    parsed = _parse_ip(ip)
    return bool(parsed and parsed.is_loopback)


class ConnectionLimiter:
    """Bounded number of concurrent sockets, in total and per client IP."""

    def __init__(self, max_total: int = WS_MAX_CONNECTIONS, max_per_ip: int = WS_MAX_PER_IP):
        self.max_total = max_total
        self.max_per_ip = max_per_ip
        self._per_ip: Dict[str, int] = {}
        self._total = 0
        self._lock = threading.Lock()

    def acquire(self, ip: str) -> Optional[str]:
        """Reserve a slot. Returns None on success, or the reason it was refused."""
        with self._lock:
            if self._total >= self.max_total:
                return "server_busy"
            if self._per_ip.get(ip, 0) >= self.max_per_ip:
                return "too_many_connections"
            self._total += 1
            self._per_ip[ip] = self._per_ip.get(ip, 0) + 1
            return None

    def release(self, ip: str) -> None:
        with self._lock:
            if self._per_ip.get(ip, 0) <= 0:
                return
            self._total = max(0, self._total - 1)
            left = self._per_ip[ip] - 1
            if left:
                self._per_ip[ip] = left
            else:
                del self._per_ip[ip]

    @property
    def active(self) -> int:
        return self._total


_SOF_MARKERS = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _jpeg_size(data: bytes) -> Optional[Tuple[int, int]]:
    """(width, height) from the first Start-Of-Frame marker, or None."""
    n = len(data)
    i = 2  # after SOI
    while i + 4 <= n:
        if data[i] != 0xFF:
            return None
        while i < n and data[i] == 0xFF:      # fill bytes
            i += 1
        if i >= n:
            return None
        marker = data[i]
        i += 1
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:   # standalone markers carry no length
            continue
        if marker in (0xD9, 0xDA) or i + 2 > n:         # EOI / start of scan before any frame header
            return None
        length = int.from_bytes(data[i:i + 2], "big")
        if marker in _SOF_MARKERS:
            if i + 7 > n:
                return None
            height = int.from_bytes(data[i + 3:i + 5], "big")
            width = int.from_bytes(data[i + 5:i + 7], "big")
            return width, height
        if length < 2:
            return None
        i += length
    return None


def _png_size(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def check_frame_header(
    data: bytes,
    max_side: int = WS_MAX_FRAME_SIDE,
    max_pixels: int = WS_MAX_FRAME_PIXELS,
) -> Tuple[int, int]:
    """Read only the image header and refuse oversized frames BEFORE decoding.

    Only JPEG and PNG are accepted (the app sends JPEG).  The header is parsed by hand on
    purpose: PIL.Image.open is monkey-patched by ultralytics to ``pip install pi-heif`` at
    runtime when it fails to read something, which a hostile client must never be able to
    trigger from the request path.

    Returns (width, height); raises ValueError with a short reason otherwise.
    """
    if data[:2] == b"\xff\xd8":
        size = _jpeg_size(data)
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        size = _png_size(data)
    else:
        size = None
    if size is None:
        raise ValueError("unreadable image")
    width, height = size
    if width <= 0 or height <= 0:
        raise ValueError("empty image")
    if max(width, height) > max_side or width * height > max_pixels:
        raise ValueError(f"image too large ({width}x{height})")
    return width, height
