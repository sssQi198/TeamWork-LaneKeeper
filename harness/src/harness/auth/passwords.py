"""Password hashing with ``hashlib.scrypt`` and a per-user random salt.

Stored form: ``scrypt$<n>$<r>$<p>$<salt b64>$<hash b64>``. Only the parameter
set in ``_ALLOWED`` is accepted, so a row cannot request an unbounded amount
of memory. Comparison uses ``hmac.compare_digest``.
"""

import hashlib
import hmac
import secrets
from base64 import urlsafe_b64decode, urlsafe_b64encode

_N = 2**14
_R = 8
_P = 1
_DKLEN = 32
_SALT_LEN = 16
_MAXMEM = 64 * 1024 * 1024
_ALLOWED = {(_N, _R, _P)}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(_SALT_LEN)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_N,
        r=_R,
        p=_P,
        dklen=_DKLEN,
        maxmem=_MAXMEM,
    )
    return _format(_N, _R, _P, salt, derived)


def verify_password(password: str, stored: str) -> bool:
    parsed = _parse(stored)
    if parsed is None:
        return False
    n, r, p, salt, expected = parsed
    try:
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=_MAXMEM,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(derived, expected)


def dummy_verify(password: str) -> None:
    """Spend a scrypt verification so missing users are not obviously faster."""
    verify_password(password, _DUMMY_HASH)


def _format(n: int, r: int, p: int, salt: bytes, derived: bytes) -> str:
    return "scrypt${}${}${}${}${}".format(
        n,
        r,
        p,
        urlsafe_b64encode(salt).decode("ascii"),
        urlsafe_b64encode(derived).decode("ascii"),
    )


def _parse(stored: str) -> tuple[int, int, int, bytes, bytes] | None:
    try:
        algorithm, n_text, r_text, p_text, salt_text, hash_text = stored.split("$")
        if algorithm != "scrypt":
            return None
        n, r, p = int(n_text), int(r_text), int(p_text)
        if (n, r, p) not in _ALLOWED:
            return None
        salt = urlsafe_b64decode(salt_text.encode("ascii"))
        derived = urlsafe_b64decode(hash_text.encode("ascii"))
    except (ValueError, TypeError):
        return None
    if not salt or not derived:
        return None
    return n, r, p, salt, derived


_DUMMY_HASH = hash_password("dummy-password-not-used")
