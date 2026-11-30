"""Tests of the two-factor authentication helpers (TOTP, recovery codes, challenge token)."""
import sys
import time
from pathlib import Path

import pyotp

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import twofa  # noqa: E402


def test_code_accepted_once_and_with_drift():
    s = twofa.new_secret()
    now = time.time()
    code = pyotp.TOTP(s).at(now)
    step = twofa.verify_code(s, code, 0, now=now)
    assert step is not None
    assert twofa.verify_code(s, code, step, now=now) is None          # no replay
    assert twofa.verify_code(s, pyotp.TOTP(s).at(now - 30), 0, now=now) is not None
    assert twofa.verify_code(s, pyotp.TOTP(s).at(now - 120), 0, now=now) is None
    assert twofa.verify_code(s, "12345", 0, now=now) is None
    assert twofa.verify_code("", code, 0, now=now) is None


def test_recovery_codes_single_use():
    codes, stored = twofa.new_recovery_codes()
    assert len(codes) == 10 and codes[0] not in stored
    rest = twofa.use_recovery_code(stored, codes[3].upper())
    assert rest is not None and twofa.use_recovery_code(rest, codes[3]) is None
    assert twofa.use_recovery_code(stored, "nope") is None


def test_challenge_token_purpose_and_key():
    t = twofa.challenge_token("u1", "setup", "k")
    assert twofa.read_challenge(t, "setup", "k") == "u1"
    assert twofa.read_challenge(t, "other", "k") is None
    assert twofa.read_challenge(t, "setup", "x") is None


def test_qr_is_svg():
    assert twofa.qr_data_uri(twofa.provisioning_uri(twofa.new_secret(), "a@b.org")).startswith("data:image/svg+xml")
