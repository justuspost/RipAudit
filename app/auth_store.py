import hashlib
import json
import os
import secrets
import tempfile
import threading
from pathlib import Path

import paths

ITERATIONS = 600_000
lock = threading.RLock()


def ready():
    return paths.auth_file().is_file()


def _read():
    return json.loads(paths.auth_file().read_text())


def verify(username, password):
    with lock:
        if not ready():
            return False
        data = _read()
        expected_user = str(data.get("username", "admin"))
        salt = bytes.fromhex(data["salt"])
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), salt, ITERATIONS
        ).hex()
        return secrets.compare_digest(
            username.encode(), expected_user.encode()
        ) and secrets.compare_digest(digest, data["digest"])


def _write(data, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, indent=2) + "\n"
    descriptor, name = tempfile.mkstemp(
        prefix=".auth-", suffix=".tmp", dir=destination.parent
    )
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(0o600)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def save_password(password, username="admin"):
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    if password != password.strip() or any(char.isspace() for char in password):
        raise ValueError("Password cannot contain spaces")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt, ITERATIONS
    ).hex()
    with lock:
        _write(
            {"username": username, "salt": salt.hex(), "digest": digest},
            paths.auth_file(),
        )


def ensure_setup_token():
    if ready():
        return
    token_path = paths.setup_token_file()
    if token_path.exists():
        return
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    descriptor, name = tempfile.mkstemp(
        prefix=".setup-", suffix=".tmp", dir=token_path.parent
    )
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(token + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(0o600)
        os.replace(temporary, token_path)
    finally:
        temporary.unlink(missing_ok=True)


def setup_token_matches(token):
    token_path = paths.setup_token_file()
    if not token_path.is_file():
        return False
    expected = token_path.read_text().strip()
    return bool(expected) and secrets.compare_digest(token, expected)


def clear_setup_token():
    paths.setup_token_file().unlink(missing_ok=True)
