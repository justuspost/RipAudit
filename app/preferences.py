import copy
import json
import math
import threading
from urllib.parse import urlparse

import files
import paths

lock = threading.RLock()

DEFAULTS = {
    "thresholds": {
        "short_minutes": 2.0,
        "short_percent": 3.0,
        "long_minutes": 5.0,
        "long_percent": 10.0,
    },
    "path_mappings": [],
    "minimum_age_minutes": 60,
    "check_unindexed": True,
    "ignore": ["*.part", "*.partial", "*.tmp", "*/.*", "*/@eaDir/*", "*/#recycle/*"],
    "server": {"url": "", "folder": ""},
    "notify": {
        "kind": "none",
        "url": "",
        "token": "",
        "full_paths": False,
        "digest": False,
        "digest_hour": 8,
    },
}


def merged(base, saved):
    result = copy.deepcopy(base)
    for key, value in saved.items():
        if key not in result:
            continue
        if isinstance(result[key], dict):
            if isinstance(value, dict):
                result[key] = merged(result[key], value)
        else:
            result[key] = value
    return result


def load():
    with lock:
        try:
            saved = json.loads(paths.preferences_file().read_text())
            result = merged(DEFAULTS, saved if isinstance(saved, dict) else {})
            validate(result)
            return result
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return copy.deepcopy(DEFAULTS)


def check_url(url):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("The URL must start with http:// or https://.")
    if parsed.username or parsed.password:
        raise ValueError("Do not put credentials in the URL.")


def validate(data):
    limits = data["thresholds"]
    for value in limits.values():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("Limits must be numbers.")
        if not math.isfinite(value) or not 0 <= value <= 600:
            raise ValueError("Limits must be from 0 to 600.")
    age = data["minimum_age_minutes"]
    if isinstance(age, bool) or not isinstance(age, int) or not 0 <= age <= 10080:
        raise ValueError("The settling time must be 0 to 10080 minutes.")
    seen = set()
    for item in data["path_mappings"]:
        for key in ("plex", "container"):
            value = item[key]
            if not value or ".." in value.replace("\\", "/").split("/"):
                raise ValueError("Each path mapping needs two paths without '..'.")
        root = str(paths.media_root()).rstrip("/")
        target = item["container"].rstrip("/")
        if target != root and not target.startswith(root + "/"):
            raise ValueError(f"The RipAudit side of a mapping must be inside {root}.")
        key = item["plex"].replace("\\", "/").rstrip("/")
        if key in seen:
            raise ValueError("The same Plex path is mapped twice.")
        seen.add(key)
    if not all(isinstance(item, str) for item in data["ignore"]):
        raise ValueError("Ignore patterns must be text.")
    server = data["server"]
    if server["url"]:
        check_url(server["url"])
    parts = server["folder"].split("/")
    if server["folder"] and (parts[:2] != ["", "mnt"] or ".." in parts):
        raise ValueError("The media folder on Unraid must start with /mnt/, without '..'.")
    notify = data["notify"]
    if notify["kind"] not in ("none", "ntfy", "webhook"):
        raise ValueError("Choose Off, ntfy, or Webhook.")
    if notify["kind"] != "none" or notify["url"]:
        check_url(notify["url"])
    if any(char.isspace() for char in notify["token"]):
        raise ValueError("Tokens cannot contain spaces.")
    hour = notify["digest_hour"]
    if isinstance(hour, bool) or not isinstance(hour, int) or not 0 <= hour <= 23:
        raise ValueError("The digest hour must be 0 to 23.")


def save(data):
    data = merged(DEFAULTS, data)
    validate(data)
    with lock:
        files.write_json(paths.preferences_file(), data, ".preferences-")
    return data
