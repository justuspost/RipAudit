import hashlib
import hmac
import json
import secrets
import threading
import time

import files
import job_store
import paths

ITERATIONS = 600_000
MINIMUM_LENGTH = 12
SESSION_DAYS = 30
MAX_FAILURES = 5
FAILURE_WINDOW = 300
lock = threading.RLock()
failures = {}


def ready():
    return paths.auth_file().is_file()


def _read():
    return json.loads(paths.auth_file().read_text())


def verify(username, password):
    if not ready():
        return False
    data = _read()
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8", "replace"),
        bytes.fromhex(data["salt"]),
        ITERATIONS,
    ).hex()
    same_user = secrets.compare_digest(
        username.encode("utf-8", "replace"),
        str(data.get("username", "admin")).encode(),
    )
    return secrets.compare_digest(digest, data["digest"]) and same_user


def check_password(password):
    # Passwords saved by earlier releases keep working whatever their length.
    if not isinstance(password, str) or len(password) < MINIMUM_LENGTH:
        raise ValueError(f"Use at least {MINIMUM_LENGTH} characters.")
    if password != password.strip():
        raise ValueError("The password cannot start or end with a space.")


def save_password(password, username="admin"):
    check_password(password)
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS).hex()
    with lock:
        files.write_json(
            paths.auth_file(),
            {"username": username, "salt": salt.hex(), "digest": digest},
            ".auth-",
        )


def blocked(client):
    with lock:
        recent = [at for at in failures.get(client, []) if time.time() - at < FAILURE_WINDOW]
        if recent:
            failures[client] = recent
        else:
            failures.pop(client, None)
        return len(recent) >= MAX_FAILURES


def failed(client):
    with lock:
        if len(failures) > 1000:
            failures.clear()
        failures.setdefault(client, []).append(time.time())


def succeeded(client):
    with lock:
        failures.pop(client, None)


def _hash(token):
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def open_session():
    token = secrets.token_urlsafe(32)
    now = time.time()
    with job_store.connect() as db:
        db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        db.execute(
            "INSERT INTO sessions(token_hash, created_at, expires_at) VALUES (?, ?, ?)",
            (_hash(token), job_store.timestamp(), now + SESSION_DAYS * 86400),
        )
    return token


def session_valid(token):
    if not token:
        return False
    with job_store.connect() as db:
        now = time.time()
        row = db.execute(
            "SELECT expires_at FROM sessions WHERE token_hash=? AND expires_at >= ?",
            (_hash(token), now),
        ).fetchone()
        if row is None:
            return False
        # Each day of use extends the session, so only an unused one expires.
        if row["expires_at"] < now + (SESSION_DAYS - 1) * 86400:
            db.execute(
                "UPDATE sessions SET expires_at=? WHERE token_hash=?",
                (now + SESSION_DAYS * 86400, _hash(token)),
            )
    return True


def close_session(token):
    with job_store.connect() as db:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (_hash(token),))


def close_all_sessions():
    with job_store.connect() as db:
        db.execute("DELETE FROM sessions")


def form_token(session):
    """Tied to the session, so an open page still works after an update."""
    return hmac.new(
        session.encode("utf-8", "replace"), b"ripaudit-form", hashlib.sha256
    ).hexdigest()


def ensure_setup_token():
    if ready() or paths.setup_token_file().exists():
        return
    files.write_text(paths.setup_token_file(), secrets.token_urlsafe(32) + "\n", ".setup-")


def setup_token_matches(token):
    token_path = paths.setup_token_file()
    if not token_path.is_file():
        return False
    expected = token_path.read_text().strip()
    return bool(expected) and secrets.compare_digest(token.encode(), expected.encode())


def clear_setup_token():
    paths.setup_token_file().unlink(missing_ok=True)
