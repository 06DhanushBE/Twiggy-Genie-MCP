"""Small crypto helpers: password hashing, random tokens, hashed storage."""
import hashlib
import hmac
import secrets
from datetime import datetime, timezone

from app.core.config import APP_SECRET

_SCRYPT = dict(n=2**14, r=8, p=1)


def now() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def sha(text: str) -> str:
    """Hash for long random values (tokens, session ids). Fast is fine: they can't be guessed."""
    return hashlib.sha256(text.encode()).hexdigest()


def hmac_code(*parts: str) -> str:
    """Keyed hash for 6-digit codes, so a leaked table can't be brute-forced offline."""
    return hmac.new(APP_SECRET, ":".join(parts).encode(), hashlib.sha256).hexdigest()


def random_token() -> str:
    return secrets.token_urlsafe(32)


def random_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    return f"{salt}:{hashlib.scrypt(password.encode(), salt=salt.encode(), **_SCRYPT).hex()}"


_DUMMY = hash_password(secrets.token_hex(8))


def verify_password(password: str, stored: str | None) -> bool:
    """Always runs scrypt, so unknown emails take as long as wrong passwords."""
    salt, _, digest = (stored or _DUMMY).partition(":")
    attempt = hashlib.scrypt(password.encode(), salt=salt.encode(), **_SCRYPT).hex()
    return stored is not None and hmac.compare_digest(attempt, digest)
