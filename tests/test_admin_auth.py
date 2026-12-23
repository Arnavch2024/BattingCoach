"""Tests for the admin console authentication (admin_auth.py + the iat claim in auth.py)."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from admin_auth import (  # noqa: E402
    AdminAuthError,
    FailureTracker,
    authenticate_admin,
    parse_admin_emails,
)
from auth import (  # noqa: E402
    create_session_token,
    looks_like_session_token,
    verify_session_claims,
    verify_session_token,
)

SECRET = "s" * 64
KEY = "K3y-" + "x" * 39            # the break-glass access key
ADMINS = parse_admin_emails("Owner@Example.com, coach@example.com")
NOW = 1_800_000_000.0


def auth(header, tracker=None, *, key=KEY, admins=ADMINS, ip="1.2.3.4", now=NOW, max_age=24 * 3600):
    return authenticate_admin(
        header,
        client_key=ip,
        session_secret=SECRET,
        admin_emails=admins,
        static_token=key,
        tracker=tracker if tracker is not None else FailureTracker(),
        max_session_age=max_age,
        now=now,
    )


def session(email, issued=NOW - 60, ttl=7 * 24 * 3600):
    return "Bearer " + create_session_token(email, SECRET, ttl=ttl, now=issued)


def denied(header, **kw):
    with pytest.raises(AdminAuthError) as exc:
        auth(header, **kw)
    return exc.value


# ── allowlist parsing ────────────────────────────────────────────────────────────────
def test_parse_admin_emails_handles_separators_case_and_blanks():
    assert parse_admin_emails("A@x.com; b@y.com\n C@z.com ,, ") == frozenset({"a@x.com", "b@y.com", "c@z.com"})
    assert parse_admin_emails("") == frozenset()
    assert parse_admin_emails(None) == frozenset()


# ── Google admin session ─────────────────────────────────────────────────────────────
def test_allowlisted_google_session_is_admin_case_insensitively():
    ident = auth(session("OWNER@example.COM"))
    assert (ident.method, ident.who) == ("google", "owner@example.com")


def test_signed_in_user_who_is_not_an_admin_gets_403_and_is_not_counted():
    tracker = FailureTracker()
    for _ in range(20):
        err = denied(session("athlete@example.com"), tracker=tracker)
        assert err.status == 403 and not err.counts
    assert len(tracker) == 0


def test_no_allowlist_means_google_sessions_never_grant_admin():
    assert denied(session("owner@example.com"), admins=frozenset()).status == 403


def test_admin_session_must_be_recent():
    assert denied(session("owner@example.com", issued=NOW - 25 * 3600)).status == 401
    assert auth(session("owner@example.com", issued=NOW - 23 * 3600)).method == "google"


def test_old_session_without_iat_is_rejected_for_admin():
    import base64, hashlib, hmac, json
    body = base64.urlsafe_b64encode(json.dumps({"email": "owner@example.com", "exp": int(NOW + 999)}).encode()).rstrip(b"=").decode()
    sig = base64.urlsafe_b64encode(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    assert verify_session_token(f"{body}.{sig}", SECRET, NOW) == "owner@example.com"   # still fine for athletes
    assert denied(f"Bearer {body}.{sig}").status == 401


def test_session_issued_in_the_future_is_rejected():
    assert denied(session("owner@example.com", issued=NOW + 3600)).status == 401


def test_forged_and_expired_sessions_are_401_and_never_counted():
    tracker = FailureTracker()
    forged = create_session_token("owner@example.com", "wrong-secret", now=NOW - 60)
    expired = create_session_token("owner@example.com", SECRET, ttl=10, now=NOW - 1000)
    for tok in (forged, expired):
        err = denied("Bearer " + tok, tracker=tracker)
        assert err.status == 401 and not err.counts
    assert len(tracker) == 0


def test_google_admin_is_never_locked_out_by_access_key_failures():
    tracker = FailureTracker()
    for _ in range(10):
        denied("Bearer nope", tracker=tracker)
    assert tracker.is_locked("1.2.3.4", NOW)
    assert auth(session("owner@example.com"), tracker).method == "google"


# ── break-glass access key ───────────────────────────────────────────────────────────
def test_correct_key_is_admin():
    assert auth("Bearer " + KEY).method == "token"


def test_wrong_key_is_403_and_counted():
    err = denied("Bearer " + KEY[:-1] + "X")
    assert err.status == 403 and err.counts


def test_lockout_after_five_wrong_keys_even_for_the_right_key():
    tracker = FailureTracker()
    for _ in range(5):
        denied("Bearer wrong", tracker=tracker)
    assert denied("Bearer " + KEY, tracker=tracker).status == 429


def test_lockout_is_per_client_and_expires():
    tracker = FailureTracker()
    for _ in range(5):
        denied("Bearer wrong", tracker=tracker, ip="9.9.9.9")
    assert denied("Bearer wrong", tracker=tracker, ip="9.9.9.9").status == 429
    assert auth("Bearer " + KEY, tracker, ip="8.8.8.8").method == "token"       # someone else is unaffected
    assert auth("Bearer " + KEY, tracker, ip="9.9.9.9", now=NOW + 301).method == "token"   # window passed


def test_success_clears_the_failure_count():
    tracker = FailureTracker()
    for _ in range(4):
        denied("Bearer wrong", tracker=tracker)
    auth("Bearer " + KEY, tracker)
    for _ in range(4):
        denied("Bearer wrong", tracker=tracker)
    assert not tracker.is_locked("1.2.3.4", NOW)


def test_missing_or_malformed_credentials_are_401_and_not_counted():
    tracker = FailureTracker()
    for header in (None, "", "Bearer ", "Bearer    ", "Basic abc", "bearer " + KEY):
        err = denied(header, tracker=tracker)
        assert err.status == 401 and not err.counts
    assert len(tracker) == 0


def test_key_disabled_means_empty_credential_cannot_match():
    # ADMIN_API_TOKEN unset must never turn into "empty string matches empty string".
    assert denied("Bearer x", key="").status == 401
    assert denied("Bearer ", key="").status == 401


def test_unicode_and_huge_credentials_do_not_crash():
    for cred in ("é" * 50, "\ud800" * 5, "a" * 100_000, "\x00\x01"):
        err = denied("Bearer " + cred)
        assert err.status in (401, 403)


def test_key_comparison_does_not_depend_on_length_prefix():
    # a prefix of the real key, or the key plus junk, must not match
    assert denied("Bearer " + KEY[:10]).status == 403
    assert denied("Bearer " + KEY + "x").status == 403


# ── FailureTracker ───────────────────────────────────────────────────────────────────
def test_tracker_is_bounded():
    tracker = FailureTracker(max_keys=100)
    for i in range(1000):
        tracker.record(f"ip-{i}", NOW)
    assert len(tracker) == 100


def test_tracker_retry_after_counts_down():
    tracker = FailureTracker()
    for _ in range(5):
        tracker.record("ip", NOW)
    assert tracker.retry_after("ip", NOW) == 300
    assert 1 <= tracker.retry_after("ip", NOW + 250) <= 50
    assert tracker.retry_after("ip", NOW + 301) == 0


# ── auth.py ──────────────────────────────────────────────────────────────────────────
def test_new_tokens_carry_iat_and_old_api_is_unchanged():
    tok = create_session_token("a@b.com", SECRET, now=NOW)
    assert verify_session_claims(tok, SECRET, NOW + 5) == {"email": "a@b.com", "iat": int(NOW)}
    assert verify_session_token(tok, SECRET, NOW + 5) == "a@b.com"
    assert verify_session_claims(tok, SECRET, NOW + 8 * 24 * 3600) is None


def test_looks_like_session_token():
    assert looks_like_session_token(create_session_token("a@b.com", "anything"))
    for junk in ("", "abc", "a.b", "a.b.c", KEY, "é.é"):
        assert not looks_like_session_token(junk)
