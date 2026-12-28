import json
import threading
from urllib.parse import urlparse

import files
import paths

lock = threading.RLock()


def validate(settings):
    if not isinstance(settings, dict):
        raise ValueError("Configuration must be an object")
    url = settings.get("plex_url", "")
    if not isinstance(url, str):
        raise ValueError("The Plex URL is not valid.")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("The Plex URL must start with http:// or https://.")
    if parsed.username or parsed.password:
        raise ValueError("Do not put credentials in the Plex URL.")
    names = {"plex_token": "Plex token", "tmdb_token": "TMDB token"}
    for key in names:
        value = settings.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Enter the {names[key]}.")
        if any(char.isspace() for char in value):
            raise ValueError("Tokens cannot contain spaces.")
    libraries = settings.get("library_ids", ["1"])
    if not isinstance(libraries, list) or not libraries:
        raise ValueError("Select at least one movie library")
    if any(not str(item).isdigit() for item in libraries):
        raise ValueError("Invalid library selection")


def parse_libraries(value):
    found = [item.strip() for item in value.split(",") if item.strip()]
    if not found or any(not (item.isascii() and item.isdigit()) for item in found):
        raise ValueError("Movie library IDs must be numbers, separated by commas.")
    return list(dict.fromkeys(str(int(item)) for item in found))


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
    with lock:
        files.write_json(paths.config_file(), settings, ".config-")


def public_summary():
    settings = load()
    return {
        "plex_url": settings["plex_url"],
        "library_ids": [str(item) for item in settings.get("library_ids", ["1"])],
        "plex_token_configured": bool(settings.get("plex_token")),
        "tmdb_token_configured": bool(settings.get("tmdb_token")),
    }
