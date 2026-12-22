"""Admin console authentication.

Two ways in, both checked on the server for every request:

1. **Google admin session (preferred).**  The same signed session token athletes get after
   Google sign-in (see auth.py), accepted only when the verified email is in ``ADMIN_EMAILS``
   and the sign-in is recent (``ADMIN_SESSION_MAX_HOURS``).  It carries an identity, so
   every request can be attributed, and access is revoked by editing the allowlist.
2. **Break-glass access key** (``ADMIN_API_TOKEN``).  A static shared secret, kept so the
   console is reachable if Google sign-in is down or ``ADMIN_EMAILS`` is not configured yet.
   Only this path is subject to the failed-attempt lockout.

Lockout design (OWASP: a lockout must not become a way to lock other people out):
* only *wrong credentials* count - a request with no credentials, or a session token for a
  non-admin, is not a guess and is never counted;
* it is keyed by client IP and applies only to the access-key path, so an admin signed in with
  Google is never locked out by someone else's failures;
* the table is bounded, so rotating source addresses cannot grow it without limit.

Pure stdlib + auth.py so it is unit-tested without the ML stack.
"""
from __future__ import annotations

import collections
import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Deque, Dict, FrozenSet, Optional

from auth import looks_like_session_token, verify_session_claims

MAX_FAILURES = 5
LOCKOUT_SECONDS = 300
MAX_TRACKED_KEYS = 10_000


@dataclass(frozen=True)
class AdminIdentity:
    method: str   # "google" | "token"
    who: str      # verified email, or "access-key"


class AdminAuthError(Exception):
    """Authentication failed. ``counts`` says whether it was a wrong-credential guess."""

    def __init__(self, status: int, detail: str, counts: bool = False):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.counts = counts


def parse_admin_emails(raw: Optional[str]) -> FrozenSet[str]:
    """'A@x.com, b@y.com' -> {'a@x.com', 'b@y.com'} (comma/space/semicolon separated)."""
    if not raw:
        return frozenset()
    cleaned = raw.replace(";", ",").replace("\n", ",").replace(" ", ",")
    return frozenset(part.strip().lower() for part in cleaned.split(",") if part.strip())


class FailureTracker:
    """Sliding-window failed-attempt counter with a hard cap on tracked keys."""

    def __init__(self, max_failures: int = MAX_FAILURES, window: int = LOCKOUT_SECONDS,
                 max_keys: int = MAX_TRACKED_KEYS):
        self.max_failures = max_failures
        self.window = window
        self.max_keys = max_keys
        self._failures: "collections.OrderedDict[str, Deque[float]]" = collections.OrderedDict()

    def _prune(self, key: str, now: float) -> Deque[float]:
        attempts = self._failures.get(key)
        if attempts is None:
            return collections.deque()
        while attempts and now - attempts[0] >= self.window:
            attempts.popleft()
        if not attempts:
            del self._failures[key]
        return attempts

    def is_locked(self, key: str, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        return len(self._prune(key, now)) >= self.max_failures

    def retry_after(self, key: str, now: Optional[float] = None) -> int:
        now = time.time() if now is None else now
        attempts = self._prune(key, now)
        if len(attempts) < self.max_failures:
            return 0
        return max(1, int(self.window - (now - attempts[0])))

    def record(self, key: str, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        attempts = self._prune(key, now)
        attempts.append(now)
        self._failures[key] = attempts
        self._failures.move_to_end(key)
        while len(self._failures) > self.max_keys:   # evict the least recently active
            self._failures.popitem(last=False)

    def clear(self, key: str) -> None:
        self._failures.pop(key, None)

    def __len__(self) -> int:
        return len(self._failures)


# Both sides are MACed with a random per-process key before comparing. compare_digest then
# sees equal-length byte strings for any input (including non-ASCII), so the comparison time
# does not depend on the access key's length. Nothing is stored; this is not password hashing.
_COMPARE_KEY = secrets.token_bytes(32)


def _digest(value: str) -> bytes:
    return hmac.new(_COMPARE_KEY, value.encode("utf-8", "surrogatepass"), "sha256").digest()


def authenticate_admin(
    authorization: Optional[str],
    *,
    client_key: str,
    session_secret: str,
    admin_emails: FrozenSet[str],
    static_token: str,
    tracker: FailureTracker,
    max_session_age: Optional[float] = 24 * 3600,
    now: Optional[float] = None,
) -> AdminIdentity:
    """Return who the caller is, or raise AdminAuthError (never returns a falsy value)."""
    current = time.time() if now is None else now

    if not authorization or not authorization.startswith("Bearer "):
        raise AdminAuthError(401, "Admin credentials required.")
    credential = authorization[7:].strip()
    if not credential:
        raise AdminAuthError(401, "Admin credentials required.")

    # 1. Google admin session
    claims = verify_session_claims(credential, session_secret, current)
    if claims is not None:
        email = claims["email"].strip().lower()
        if email not in admin_emails:
            raise AdminAuthError(403, "This account does not have admin access.")
        iat = claims["iat"]
        if max_session_age is not None and (iat is None or current - iat > max_session_age):
            raise AdminAuthError(401, "Admin access needs a recent sign-in. Sign in with Google again.")
        if iat is not None and iat > current + 300:   # minted in the future: clock/forgery oddity
            raise AdminAuthError(401, "Invalid session. Sign in with Google again.")
        return AdminIdentity("google", email)

    # A session-shaped credential that failed validation is an expired or forged session,
    # not a guess at the access key: say so, and do not count it towards the lockout.
    if looks_like_session_token(credential):
        raise AdminAuthError(401, "Session expired or invalid. Sign in with Google again.")

    # 2. Break-glass access key
    if not static_token:
        raise AdminAuthError(401, "Invalid or expired credentials.")
    if tracker.is_locked(client_key, current):
        raise AdminAuthError(429, "Too many failed attempts. Try again later.")
    if hmac.compare_digest(_digest(credential), _digest(static_token)):
        tracker.clear(client_key)
        return AdminIdentity("token", "access-key")
    tracker.record(client_key, current)
    raise AdminAuthError(403, "Invalid admin credentials.", counts=True)
