import fnmatch
import json
import logging
import math
import os
import re
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import connections
import job_store
import paths
import preferences
import quality
import settings_store

log = logging.getLogger("ripaudit")
PROBE_TIMEOUT = 90
TMDB_DAYS = 30
VIDEO = {".mkv", ".mp4"}
EXTRA_FOLDERS = {
    "behind the scenes",
    "deleted scenes",
    "featurettes",
    "interviews",
    "scenes",
    "shorts",
    "trailers",
    "other",
    "extras",
}
EXTRA_NAME = re.compile(
    r"-(behindthescenes|deleted|featurette|interview|scene|short|trailer|other)$", re.I
)
# Failed lookups in a row before a scan stops waiting on a service.
GIVE_UP = 5
tmdb_failures = 0
config = None
prefs = preferences.DEFAULTS


def reload_config():
    global config, prefs, tmdb_failures
    tmdb_failures = 0
    config = settings_store.load()
    prefs = preferences.load()
    return config


def plex_get(path):
    return connections.plex(config or reload_config(), path)


def tmdb_get(path):
    global tmdb_failures
    if tmdb_failures >= GIVE_UP:
        raise connections.RemoteError("TMDB could not be reached")
    time.sleep(0.05)
    try:
        data = connections.tmdb(config or reload_config(), path)
    except connections.RemoteError as error:
        if error.code != 404:
            tmdb_failures += 1
        raise
    tmdb_failures = 0
    return data


def libraries():
    return connections.movie_libraries(config or reload_config())


def movie_entries(library):
    offset = 0
    while True:
        page = plex_get(
            f"/library/sections/{int(library)}/all?type=1"
            f"&X-Plex-Container-Start={offset}&X-Plex-Container-Size=100"
        )
        entries = page.findall("Video")
        yield from entries
        offset += len(entries)
        total = page.get("totalSize")
        if not entries or (total is not None and offset >= int(total)):
            return


def local_path(filename):
    """Translate a path Plex reports into one this container can open."""
    plain = filename.replace("\\", "/")
    best = None
    for item in prefs["path_mappings"]:
        prefix = item["plex"].replace("\\", "/").rstrip("/")
        inside = plain == prefix or plain.startswith(prefix + "/")
        if inside and (best is None or len(prefix) > len(best[0])):
            best = (prefix, item["container"].rstrip("/"))
    return best[1] + plain[len(best[0]) :] if best else filename


def languages(streams, kind):
    return [
        str((item.get("tags") or {}).get("language") or "und")
        for item in streams
        if item.get("codec_type") == kind
    ]


def clock_seconds(value):
    match = re.fullmatch(r"(\d+):(\d\d):(\d\d(?:\.\d+)?)", str(value or ""))
    if not match:
        return None
    return int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])


def positive(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def read_probe(output, messages=""):
    try:
        data = json.loads(output)
    except ValueError:
        raise RuntimeError("PROBE_FAILED") from None
    streams = data.get("streams") or []
    videos = [
        item
        for item in streams
        if item.get("codec_type") == "video"
        and not (item.get("disposition") or {}).get("attached_pic")
    ]
    lengths = [
        value
        for item in videos
        for value in [
            positive(item.get("duration"))
            or positive(clock_seconds((item.get("tags") or {}).get("DURATION")))
        ]
        if value
    ]
    # The container's own length is compared. The longest video stream is the
    # fallback for files whose container does not record one.
    seconds = positive((data.get("format") or {}).get("duration"))
    source = "container"
    if seconds is None:
        seconds, source = max(lengths, default=None), "video stream"
    if seconds is None:
        raise RuntimeError("INVALID_DURATION")
    warnings = messages.strip()[:1000]
    if lengths and abs(max(lengths) - seconds) > 60:
        warnings = (
            f"The video stream is {max(lengths) / 60:.1f} minutes but the file "
            f"reports {seconds / 60:.1f} minutes. {warnings}"
        ).strip()
    if not videos:
        warnings = f"The file has no video stream. {warnings}".strip()
    first = videos[0] if videos else {}
    return {
        "minutes": seconds / 60,
        "source": source,
        "warning": warnings,
        "video": first.get("codec_name", ""),
        "size": f"{first['width']}x{first['height']}" if first.get("width") else "",
        "audio": languages(streams, "audio"),
        "subtitles": languages(streams, "subtitle"),
        "quality": quality.read(streams, first, data.get("format") or {}),
    }


def probe(filename, need_quality=True):
    """Measure one file, reusing the saved measurement while it is unchanged."""
    path = Path(filename)
    try:
        path.resolve().relative_to(paths.media_root().resolve())
    except ValueError:
        raise RuntimeError("PATH_OUTSIDE_MEDIA_MOUNT") from None
    if not path.is_file():
        raise RuntimeError("FILE_MISSING")
    before = path.stat()
    if time.time() - before.st_mtime < prefs["minimum_age_minutes"] * 60:
        raise RuntimeError("RECENT_FILE_DEFERRED")
    mark = f"{before.st_size}|{before.st_mtime_ns}"
    key = str(filename).encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    with job_store.connect() as db:
        saved = db.execute(
            "SELECT payload FROM probe_cache WHERE path=? AND fingerprint=?", (key, mark)
        ).fetchone()
    # Releases up to 0.4.0 did not save the quality. Those files are read once more only
    # when Plex does not give it.
    reused = json.loads(saved["payload"]) if saved else {}
    if "quality" in reused or (reused and not need_quality):
        return {**reused, "bytes": before.st_size, "mark": mark, "reused": True}
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration,bit_rate:stream=codec_type,codec_name,profile,width,height"
                ",duration,bit_rate,channels,color_transfer"
                ":stream_tags=language,DURATION,BPS,BPS-eng"
                ":stream_disposition=attached_pic:stream_side_data=side_data_type",
                "-of",
                "json",
                "-i",
                "file:" + str(filename),
            ],
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=PROBE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("PROBE_TIMEOUT") from None
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError("FILE_CHANGED_DURING_CHECK")
    if result.returncode:
        detail = result.stderr.strip().splitlines()[-1:] or [""]
        raise RuntimeError(("PROBE_FAILED: " + detail[0][:300]).strip(": "))
    measured = read_probe(result.stdout, result.stderr)
    with job_store.connect() as db:
        db.execute(
            "INSERT INTO probe_cache(path, fingerprint, payload, probed_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(path) DO UPDATE SET "
            "fingerprint=excluded.fingerprint, payload=excluded.payload, "
            "probed_at=excluded.probed_at",
            (key, mark, json.dumps(measured), job_store.timestamp()),
        )
    return {**measured, "bytes": before.st_size, "mark": mark, "reused": False}


def fresh(value):
    age = datetime.now(UTC) - datetime.fromisoformat(value)
    return age < timedelta(days=TMDB_DAYS)


def tmdb_movie(movie_id, force=False):
    """Runtime for one TMDB movie. An outage falls back to the saved value."""
    movie_id = str(int(movie_id))
    with job_store.connect() as db:
        saved = db.execute("SELECT * FROM tmdb_cache WHERE movie_id=?", (movie_id,)).fetchone()
    if saved and not force and fresh(saved["fetched_at"]):
        return dict(saved)
    try:
        data = tmdb_get("/movie/" + movie_id)
    except connections.RemoteError as error:
        if saved and error.code != 404:
            return dict(saved)
        raise
    movie = {
        "movie_id": movie_id,
        "title": str(data.get("title") or ""),
        "year": str(data.get("release_date") or "")[:4],
        "minutes": positive(data.get("runtime")),
        "fetched_at": job_store.timestamp(),
    }
    with job_store.connect() as db:
        db.execute(
            "INSERT INTO tmdb_cache(movie_id, title, year, minutes, fetched_at) "
            "VALUES (:movie_id, :title, :year, :minutes, :fetched_at) "
            "ON CONFLICT(movie_id) DO UPDATE SET title=excluded.title, "
            "year=excluded.year, minutes=excluded.minutes, fetched_at=excluded.fetched_at",
            movie,
        )
    return movie


def imdb_movie(imdb_id):
    """The TMDB movie for an IMDb ID, only when exactly one matches."""
    with job_store.connect() as db:
        saved = db.execute("SELECT * FROM imdb_cache WHERE imdb_id=?", (imdb_id,)).fetchone()
    if saved and fresh(saved["fetched_at"]):
        return saved["movie_id"]
    try:
        found = tmdb_get(f"/find/{imdb_id}?external_source=imdb_id").get("movie_results", [])
    except connections.RemoteError:
        if saved:
            return saved["movie_id"]
        raise
    if len(found) != 1:
        return ""
    movie_id = str(found[0]["id"])
    with job_store.connect() as db:
        db.execute(
            "INSERT INTO imdb_cache(imdb_id, movie_id, fetched_at) VALUES (?, ?, ?) "
            "ON CONFLICT(imdb_id) DO UPDATE SET movie_id=excluded.movie_id, "
            "fetched_at=excluded.fetched_at",
            (imdb_id, movie_id, job_store.timestamp()),
        )
    return movie_id


def expected_runtime(movie):
    """Return (TMDB ID, minutes, how the movie was matched)."""
    identifiers = [guid.get("id", "") for guid in movie.findall("Guid")]
    identifiers.append(movie.get("guid", ""))
    text = " ".join(identifiers)
    match = re.search(r"(?:tmdb://|com\.plexapp\.agents\.themoviedb://)(\d+)", text)
    imdb = re.search(r"imdb://(tt\d+)", text)
    method = ""
    movie_id = ""
    if match:
        movie_id, method = match.group(1), "TMDB ID from Plex"
    elif imdb:
        movie_id, method = imdb_movie(imdb.group(1)), "IMDb ID from Plex"
    if not movie_id:
        return "", None, ""
    try:
        return movie_id, tmdb_movie(movie_id)["minutes"], method
    except connections.RemoteError as error:
        if error.code == 404:
            return movie_id, None, method
        raise


def refresh_matches():
    """Keep the runtime of hand-picked TMDB matches current."""
    with job_store.connect() as db:
        chosen = [row["movie_id"] for row in db.execute("SELECT movie_id FROM matches")]
    for movie_id in chosen:
        try:
            tmdb_movie(movie_id)
        except connections.RemoteError as error:
            log.warning("TMDB %s could not be refreshed: %s", movie_id, error)


def forget(name):
    with job_store.connect() as db:
        db.execute("DELETE FROM probe_cache WHERE path=?", (name,))


def ignored(path):
    return any(
        fnmatch.fnmatch(str(path), pattern) or fnmatch.fnmatch(path.name, pattern)
        for pattern in prefs["ignore"]
    )


def is_extra(path, root):
    """Trailers and extras stored beside a movie, using Plex's naming."""
    folders = path.relative_to(root).parts[:-1]
    return bool(EXTRA_NAME.search(path.stem)) or any(
        name.lower() in EXTRA_FOLDERS for name in folders
    )


def unindexed(folders, known):
    """Movie files in the library folders that Plex did not list."""
    media = paths.media_root().resolve()
    for folder in folders:
        root = Path(folder)
        try:
            root.resolve().relative_to(media)
        except ValueError:
            continue
        for parent, _names, names in os.walk(root):
            for name in sorted(names):
                if not name.isprintable():
                    log.warning("Skipped a file whose name cannot be displayed")
                    continue
                path = Path(parent) / name
                if (
                    path.suffix.lower() in VIDEO
                    and str(path) not in known
                    and not ignored(path)
                    and not is_extra(path, root)
                ):
                    yield str(path)
