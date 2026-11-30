"""
Two-factor authentication with time-based one-time codes (TOTP, RFC 6238), the 6-digit codes of
authenticator apps (Google/Microsoft Authenticator, FreeOTP, ...). Codes come from pyotp, the QR code from segno.

- A code is accepted within ±30 s and only once (the last used time step is stored).
- Ten single-use recovery codes are given at enrolment; only their SHA-256 hashes are stored.
- Between the password and the code the browser holds a short-lived signed token, never a session.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time

import jwt
import pyotp
import segno

ISSUER = "OnAir Flow"
STEP = 30
TOKEN_MINUTES = 10


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, account: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=account, issuer_name=ISSUER)


def qr_data_uri(text: str) -> str:
    return segno.make(text, error="m").svg_data_uri(scale=5, border=2)


def verify_code(secret: str, code: str, last_step: int, now: float | None = None) -> int | None:
    """Time step of a valid, not yet used code (±1 step of clock drift), else None."""
    code = (code or "").strip().replace(" ", "")
    if not secret or not (code.isdigit() and len(code) == 6):
        return None
    totp = pyotp.TOTP(secret)
    current = int((time.time() if now is None else now) // STEP)
    for step in (current - 1, current, current + 1):
        if step > last_step and hmac.compare_digest(totp.at(step * STEP), code):
            return step
    return None


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().lower().replace("-", "").encode()).hexdigest()


def new_recovery_codes(n: int = 10) -> tuple[list[str], str]:
    """(codes to show once, JSON of their hashes to store)."""
    codes = [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}" for _ in range(n)]
    return codes, json.dumps([_hash(c) for c in codes])


def use_recovery_code(stored: str, code: str) -> str | None:
    """Updated JSON (the code removed) if the code is valid, else None."""
    try:
        hashes = json.loads(stored or "[]")
    except ValueError:
        return None
    h = _hash(code or "")
    for i, known in enumerate(hashes):
        if hmac.compare_digest(known, h):
            return json.dumps(hashes[:i] + hashes[i + 1:])
    return None


def challenge_token(user_id: str, purpose: str, key: str) -> str:
    return jwt.encode({"sub": user_id, "pur": purpose, "exp": int(time.time()) + TOKEN_MINUTES * 60}, key, algorithm="HS256")


def read_challenge(token: str, purpose: str, key: str) -> str | None:
    try:
        data = jwt.decode(token or "", key, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    return data["sub"] if data.get("pur") == purpose else None
