"""
BatCoach session tokens.

The browser signs in with Google, the backend verifies the Google ID token
(see /api/auth/google in coach_backend.py) and then issues one of these
short-lived HMAC-signed session tokens. Every athlete API derives the caller's
email from the token, never from a client-supplied header.

Pure stdlib so it can be unit-tested without the ML stack.
"""

import base64
import hashlib
import hmac
import json
import time
from typing import Optional

SESSION_TTL_SECONDS = 7 * 24 * 3600


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())


def create_session_token(email: str, secret: str, ttl: int = SESSION_TTL_SECONDS, now: Optional[float] = None) -> str:
    issued = time.time() if now is None else now
    payload = {"email": email, "iat": int(issued), "exp": int(issued + ttl)}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    return f"{body}.{_sign(secret, body)}"


def verify_session_claims(token: str, secret: str, now: Optional[float] = None) -> Optional[dict]:
    """Returns {"email", "iat"} for a valid, unexpired token, else None.

    ``iat`` is None for tokens minted before the claim existed. Callers that need a
    recent sign-in (the admin console) must treat that as "too old".
    """
    try:
        body, sig = token.split(".", 1)
        if not hmac.compare_digest(sig, _sign(secret, body)):
            return None
        payload = json.loads(_unb64(body))
        current = time.time() if now is None else now
        if int(payload["exp"]) < current:
            return None
        email = payload["email"]
        if not (isinstance(email, str) and email):
            return None
        iat = payload.get("iat")
        return {"email": email, "iat": int(iat) if iat is not None else None}
    except Exception:
        return None


def looks_like_session_token(token: str) -> bool:
    """True if `token` is shaped like one of our session tokens (signature NOT checked).

    Lets callers tell an expired/forged session apart from some other kind of credential.
    """
    try:
        body, _sig = token.split(".")
        payload = json.loads(_unb64(body))
        return isinstance(payload, dict) and "email" in payload and "exp" in payload
    except Exception:
        return False


def verify_session_token(token: str, secret: str, now: Optional[float] = None) -> Optional[str]:
    """Returns the email for a valid, unexpired token, else None."""
    claims = verify_session_claims(token, secret, now)
    return claims["email"] if claims else None
