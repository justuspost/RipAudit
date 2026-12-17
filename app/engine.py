import json
import math
import re
import subprocess
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import settings_store

config = None
plex_url = ""
plex_headers = {}
tmdb_headers = {}
local_http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
runtime_cache = {}
args = SimpleNamespace(limit=0)


def reload_config():
    global config, plex_url, plex_headers, tmdb_headers
    config = settings_store.load()
    plex_url = config["plex_url"].rstrip("/")
    plex_headers = {
        "X-Plex-Token": config["plex_token"],
        "Accept": "application/xml",
    }
    tmdb_headers = {
        "Authorization": "Bearer " + config["tmdb_token"],
        "Accept": "application/json",
    }
    return config


def plex_get(path):
    if not plex_url:
        reload_config()
    request = urllib.request.Request(plex_url + path, headers=plex_headers)
    with local_http.open(request, timeout=30) as response:
        return ET.fromstring(response.read())


def tmdb_get(path):
    if not tmdb_headers:
        reload_config()
    request = urllib.request.Request(
        "https://api.themoviedb.org/3" + path, headers=tmdb_headers
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def movie_entries():
    if config is None:
        reload_config()
    count = 0
    for library in config.get("library_ids", ["1"]):
        offset = 0
        while True:
            page = plex_get(
                f"/library/sections/{int(library)}/all?type=1"
                f"&X-Plex-Container-Start={offset}&X-Plex-Container-Size=100"
            )
            entries = page.findall("Video")
            if not entries:
                break
            for entry in entries:
                yield entry
                count += 1
                if args.limit and count >= args.limit:
                    return
            offset += len(entries)
            total = page.get("totalSize")
            if total is not None and offset >= int(total):
                break


def probe_minutes(filename):
    path = Path(filename)
    try:
        path.resolve().relative_to(paths_media())
    except ValueError:
        raise RuntimeError("PATH_OUTSIDE_MEDIA_MOUNT")
    if not path.is_file():
        raise RuntimeError("FILE_MISSING")
    before = path.stat()
    if time.time() - before.st_mtime < 3600:
        raise RuntimeError("RECENT_FILE_DEFERRED")
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                filename,
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("PROBE_TIMEOUT")
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError("FILE_CHANGED_DURING_CHECK")
    if result.returncode:
        raise RuntimeError("PROBE_FAILED")
    seconds = float(json.loads(result.stdout)["format"]["duration"])
    if not math.isfinite(seconds) or seconds <= 0:
        raise RuntimeError("INVALID_DURATION")
    return (
        seconds / 60,
        bool(result.stderr.strip()),
        after.st_size,
        after.st_mtime_ns,
    )


def paths_media():
    import paths

    return paths.media_root().resolve()


def expected_minutes(movie):
    identifiers = [guid.get("id", "") for guid in movie.findall("Guid")]
    identifiers.append(movie.get("guid", ""))
    text = " ".join(identifiers)
    match = re.search(
        r"(?:tmdb://|com\.plexapp\.agents\.themoviedb://)(\d+)", text
    )
    movie_id = match.group(1) if match else ""
    imdb = re.search(r"tt\d+", text)
    if not movie_id and imdb:
        time.sleep(0.25)
        matches = tmdb_get(
            "/find/" + imdb.group() + "?external_source=imdb_id"
        ).get("movie_results", [])
        if len(matches) == 1:
            movie_id = str(matches[0]["id"])
    if not movie_id:
        return ("", None)
    if movie_id not in runtime_cache:
        time.sleep(0.25)
        data = tmdb_get("/movie/" + movie_id)
        value = data.get("runtime")
        runtime_cache[movie_id] = (
            float(value) if value and float(value) > 0 else None
        )
    return (movie_id, runtime_cache[movie_id])


def report_row(record):
    movie = record["movie"]
    actual = record["minutes"]
    expected = record["expected"]
    difference = None
    status = "NO_RUNTIME_ISSUE"
    note = record["error"] or record["lookup_error"]
    if record["error"]:
        status = "FILE_CHECK_ERROR"
    elif record["lookup_error"]:
        status = "TMDB_LOOKUP_ERROR"
    elif not expected:
        status = "NO_EXPECTED_RUNTIME"
    else:
        difference = expected - actual
        threshold = max(5, expected * 0.05)
        if difference > threshold:
            status = "SHORT_REVIEW"
        elif difference < -threshold:
            status = "LONG_OR_DIFFERENT_CUT"
    if record["warning"]:
        note += "; FFprobe reported warnings"
        if status == "NO_RUNTIME_ISSUE":
            status = "PROBE_WARNING_REVIEW"

    def rounded(value):
        return round(value, 2) if value is not None else ""

    return {
        "title": movie.get("title", ""),
        "year": movie.get("year", ""),
        "edition": movie.get("editionTitle", ""),
        "rating_key": movie.get("ratingKey", ""),
        "version": record["version"],
        "tmdb_id": record["tmdb_id"],
        "actual_minutes": rounded(actual),
        "expected_minutes": rounded(expected),
        "short_by_minutes": rounded(difference),
        "status": status,
        "files": " | ".join(record["files"]),
        "file_fingerprint": record.get("fingerprint", ""),
        "note": note.strip("; "),
    }
