import json
import os
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlparse

import paths

lock = threading.RLock()


def validate(settings):
    if not isinstance(settings, dict):
        raise ValueError("Configuration must be an object")
    url = settings.get("plex_url", "")
    if not isinstance(url, str):
        raise ValueError("Invalid Plex URL")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Plex URL must start with http:// or https://")
    if parsed.username or parsed.password:
        raise ValueError("Do not put credentials in the Plex URL")
    for key in ("plex_token", "tmdb_token"):
        value = settings.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} is required")
        if any(char.isspace() for char in value):
            raise ValueError("Tokens cannot contain whitespace")
    libraries = settings.get("library_ids", ["1"])
    if not isinstance(libraries, list) or not libraries:
        raise ValueError("Select at least one movie library")
    if any(not str(item).isdigit() for item in libraries):
        raise ValueError("Invalid library selection")


def ready():
    return paths.config_file().is_file()


def load():
    with lock:
        settings = json.loads(paths.config_file().read_text())
        validate(settings)
        return settings


def save(settings):
    validate(settings)
    settings = dict(settings)
    settings["library_ids"] = list(
        dict.fromkeys(str(int(item)) for item in settings["library_ids"])
    )
    destination = paths.config_file()
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(settings, indent=2) + "\n"
    with lock:
        descriptor, name = tempfile.mkstemp(
            prefix=".config-", suffix=".tmp", dir=destination.parent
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


def public_summary():
    settings = load()
    return {
        "plex_url": settings["plex_url"],
        "library_ids": [str(item) for item in settings.get("library_ids", ["1"])],
        "plex_token_configured": bool(settings.get("plex_token")),
        "tmdb_token_configured": bool(settings.get("tmdb_token")),
    }
