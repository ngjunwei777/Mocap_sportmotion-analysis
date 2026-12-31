"""Password login for when the app is hosted. With no password set, only this computer can connect."""
import hashlib
import hmac
import os
import time

PASSWORD = os.environ.get("VOICE_STUDIO_PASSWORD", "")
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
COOKIE = "voice_studio"
MAX_AGE = 30 * 24 * 3600
_failures: list[float] = []


def _sign(expiry: str) -> str:
    # Keyed by the password, so changing it signs every device out. scrypt slows guessing from a leaked cookie.
    global _key
    if _key[0] != PASSWORD:
        _key = (PASSWORD, hashlib.scrypt(PASSWORD.encode(), salt=b"voice-studio-session", n=2**14, r=8, p=1))
    return hmac.new(_key[1], expiry.encode(), hashlib.sha256).hexdigest()


_key: tuple[str, bytes] = ("", b"")


def new_session() -> str:
    expiry = str(int(time.time()) + MAX_AGE)
    return f"{expiry}.{_sign(expiry)}"


def valid_session(cookie: str) -> bool:
    expiry, _, signature = cookie.partition(".")
    return (expiry.isascii() and expiry.isdigit() and int(expiry) > time.time()
            and hmac.compare_digest(signature.encode(), _sign(expiry).encode()))


def locked() -> bool:
    _failures[:] = [t for t in _failures if t > time.time() - 60]
    return len(_failures) >= 10


def check_password(given: str) -> bool:
    ok = hmac.compare_digest(given.encode(), PASSWORD.encode())
    if not ok:
        _failures.append(time.time())
    return ok
