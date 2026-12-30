import json
import logging
import os
import threading
import uuid

import connections
import engine
import inventory
import job_store as store
import notify
import paths
import quality
import validations

log = logging.getLogger("ripaudit")
scan_lock = threading.Lock()


class ScanError(Exception):
    """A scan that must not replace the saved inventory."""


def start_job(limit=0):
    if limit != 0:
        raise ValueError("Only a full scan can be started")
    if not scan_lock.acquire(blocking=False):
        raise RuntimeError("A scan is already active")
    job_id = uuid.uuid4().hex
    try:
        with store.connect() as db:
            db.execute(
                "INSERT INTO jobs(id,status,created_at,movie_limit) VALUES (?,?,?,0)",
                (job_id, "queued", store.timestamp()),
            )
        threading.Thread(target=run_job, args=(job_id,), daemon=True).start()
    except Exception:
        scan_lock.release()
        raise
    return job_id


def cancel_job(job_id):
    with store.connect() as db:
        db.execute(
            "UPDATE jobs SET status='cancelling' WHERE id=? AND status IN ('queued','running')",
            (job_id,),
        )


def stopping(job_id):
    with store.connect() as db:
        row = db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    return row is None or row["status"] == "cancelling"


def persist(job_id, row):
    with store.connect() as db:
        db.execute(
            "INSERT INTO results(job_id,created_at,payload) VALUES (?,?,?)",
            (job_id, store.timestamp(), json.dumps(row)),
        )
        db.execute("UPDATE jobs SET completed=completed+1 WHERE id=?", (job_id,))


def measure_files(row, names, known=None):
    """Fill a row from FFprobe. A multi-part version is the sum of its files."""
    try:
        if not names or not all(names):
            raise RuntimeError("NO_FILE_PATH")
        parts = [(name, engine.probe(name, need_quality=known is None)) for name in names]
    except RuntimeError as error:
        row["note"] = str(error)
    except OSError as error:
        row["note"] = "FILE_UNREADABLE: " + (error.strerror or type(error).__name__)
    except Exception as error:
        log.exception("Could not measure a file")
        row["note"] = type(error).__name__
    else:
        first = parts[0][1]
        warnings = " ".join(part["warning"] for _name, part in parts if part["warning"])
        row.update(
            actual_minutes=round(sum(part["minutes"] for _name, part in parts), 2),
            file_fingerprint=" || ".join(f"{name}|{part['mark']}" for name, part in parts),
            probe_warning=warnings,
            duration_source=first["source"],
            video=" ".join(filter(None, (first["video"], first["size"]))),
            audio=first["audio"],
            subtitles=first["subtitles"],
            quality=quality.combine(known, first.get("quality")),
            bytes=sum(part["bytes"] for _name, part in parts),
        )
        return True
    row["status"] = "PENDING" if row["note"] == "RECENT_FILE_DEFERRED" else "FILE_CHECK_ERROR"
    return False


def measure(movie, media, version, library=""):
    names = [engine.local_path(part.get("file", "")) for part in media.findall("Part")]
    row = {
        "title": movie.get("title", ""),
        "year": movie.get("year", ""),
        "edition": movie.get("editionTitle", ""),
        "library": library,
        "rating_key": movie.get("ratingKey", ""),
        "added_at": movie.get("addedAt", ""),
        "version": version,
        "tmdb_id": "",
        "actual_minutes": "",
        "expected_minutes": "",
        "status": "MEASURED",
        "files": " | ".join(names),
        "file_fingerprint": "",
        "note": "",
    }
    measured = measure_files(row, names, quality.from_plex(media))
    try:
        movie_id, minutes, method = engine.expected_runtime(movie)
        row.update(tmdb_id=movie_id, expected_minutes=minutes or "", matched_by=method)
    except connections.RemoteError as error:
        if measured:
            row.update(status="TMDB_LOOKUP_ERROR", note=str(error))
    return row


def measure_unindexed(name):
    row = {
        "title": os.path.basename(name),
        "year": "",
        "edition": "",
        "library": "",
        "rating_key": "",
        "version": 1,
        "tmdb_id": "",
        "actual_minutes": "",
        "expected_minutes": "",
        "status": "NOT_IN_PLEX",
        "files": name,
        "file_fingerprint": "",
        "note": "Plex does not list this file.",
    }
    measure_files(row, [name])
    return row


def previous_results():
    with store.connect() as db:
        row = db.execute(
            "SELECT completed FROM jobs WHERE status='completed' AND movie_limit=0 "
            "ORDER BY finished_at DESC, created_at DESC LIMIT 1"
        ).fetchone()
    return row["completed"] if row else 0


def check_media():
    root = paths.media_root()
    try:
        with os.scandir(root) as entries:
            if next(entries, None) is not None:
                return
    except OSError:
        pass
    raise ScanError(
        f"The media folder {root} is empty or cannot be read. Check that the share "
        "is mounted. The previous results were kept."
    )


def check_files_found(rows):
    """Refuse a scan that looks like an unavailable mount, not deleted files."""
    groups = [("Plex listed", rows, 1)]
    for library in dict.fromkeys(row["library"] for row in rows):
        members = [row for row in rows if row["library"] == library]
        groups.append((f"in the Plex library {library}", members, 5))
    for label, members, minimum in groups:
        absent = sum(
            row.get("note") in ("FILE_MISSING", "PATH_OUTSIDE_MEDIA_MOUNT") for row in members
        )
        if absent >= minimum and absent * 2 > len(members):
            raise ScanError(
                f"{absent} of {len(members)} files {label} were not found in "
                f"{paths.media_root()}. Check the media mount and the path mapping "
                "in Settings. The previous results were kept."
            )


def scan(job_id):
    check_media()
    engine.reload_config()
    found = engine.libraries()
    wanted = [str(item) for item in engine.config["library_ids"]]
    unknown = [item for item in wanted if item not in found]
    if unknown:
        raise ScanError(
            f"Plex has no movie library with ID {', '.join(unknown)}. "
            "Check the library IDs in Settings."
        )
    engine.refresh_matches()
    known, statuses = set(), []

    def save(row):
        statuses.append(row)
        persist(job_id, row)

    for library in wanted:
        for entry in engine.movie_entries(library):
            if stopping(job_id):
                return "cancelled"
            title, key = entry.get("title", ""), entry.get("ratingKey", "")
            with store.connect() as db:
                db.execute("UPDATE jobs SET current_title=? WHERE id=?", (title, job_id))
            blank = {
                "title": title,
                "year": entry.get("year", ""),
                "library": found[library]["title"],
                "rating_key": key,
            }
            for part in entry.iter("Part"):
                known.add(engine.local_path(part.get("file", "")))
            try:
                movie = engine.plex_get(f"/library/metadata/{int(key)}?includeGuids=1").find(
                    "Video"
                )
                if movie is None:
                    raise ValueError("No metadata")
            except (connections.RemoteError, ValueError) as error:
                save({**blank, "status": "PLEX_ERROR", "note": str(error)})
                recent = statuses[-engine.GIVE_UP :]
                if len(recent) == engine.GIVE_UP and all(
                    row["status"] == "PLEX_ERROR" for row in recent
                ):
                    raise ScanError(
                        "Plex stopped answering during the scan. The previous results were kept."
                    ) from None
                continue
            versions = movie.findall("Media")
            if not versions:
                save({**blank, "status": "NO_MEDIA", "note": "Plex returned no media"})
            for index, media in enumerate(versions, 1):
                if stopping(job_id):
                    return "cancelled"
                for part in media.findall("Part"):
                    known.add(engine.local_path(part.get("file", "")))
                save(measure(movie, media, index, found[library]["title"]))

    if not statuses and previous_results():
        raise ScanError("Plex returned no movies. The previous results were kept.")
    check_files_found(statuses)
    unavailable = sum(row["status"] == "PLEX_ERROR" for row in statuses)
    if unavailable * 2 > len(statuses):
        raise ScanError("Plex stopped answering during the scan. The previous results were kept.")
    if engine.prefs["check_unindexed"]:
        folders = [
            engine.local_path(folder) for item in wanted for folder in found[item]["folders"]
        ]
        for name in engine.unindexed(folders, known):
            if stopping(job_id):
                return "cancelled"
            save(measure_unindexed(name))
    return "completed"


def fill_quality():
    """Ask Plex for the quality of saved duplicates that have none, without a scan.

    Returns False when it should be tried again.
    """
    if not scan_lock.acquire(blocking=False):
        return False
    try:
        job, rows = inventory.load()
        missing = {
            row["identity"]
            for versions in quality.group(rows)
            for row in versions
            if not (row.get("quality") or {}).get("width")
        }
        if not missing:
            return True
        engine.reload_config()
        with store.connect() as db:
            saved = db.execute(
                "SELECT id, payload FROM results WHERE job_id=?", (job["id"],)
            ).fetchall()
        movies = {}
        for item in saved:
            row = inventory.decode(item["payload"])
            if validations.identity(row) not in missing:
                continue
            key = int(row["rating_key"])
            if key not in movies:
                movies[key] = engine.plex_get(f"/library/metadata/{key}").findall("Video/Media")
            for media in movies[key]:
                parts = media.findall("Part")
                names = [engine.local_path(part.get("file", "")) for part in parts]
                facts = quality.from_plex(media)
                if facts and " | ".join(names) == row.get("files"):
                    row["quality"] = facts
                    row["bytes"] = sum(quality.whole(part.get("size")) for part in parts)
                    with store.connect() as db:
                        db.execute(
                            "UPDATE results SET payload=? WHERE id=?", (json.dumps(row), item["id"])
                        )
                    break
        return True
    except connections.RemoteError as error:
        log.warning("Could not get the quality of duplicates from Plex: %s", error)
        return False
    finally:
        scan_lock.release()


def run_job(job_id):
    status, failure = "failed", ""
    try:
        with store.connect() as db:
            db.execute(
                "UPDATE jobs SET status='running',started_at=? WHERE id=? AND status='queued'",
                (store.timestamp(), job_id),
            )
        status = scan(job_id)
    except (ScanError, connections.RemoteError) as error:
        failure = str(error)
        log.warning("Scan %s failed: %s", job_id[:8], failure)
    except Exception as error:
        failure = f"Unexpected error: {type(error).__name__}. See the container log."
        log.exception("Scan %s failed", job_id[:8])
    finally:
        try:
            with store.connect() as db:
                db.execute(
                    "UPDATE jobs SET status=?,finished_at=?,error=?,current_title='' WHERE id=?",
                    (status, store.timestamp(), failure, job_id),
                )
        finally:
            scan_lock.release()
    if status != "cancelled":
        try:
            if status == "completed":
                store.prune()
                notify.after_scan()
            else:
                notify.scan_failed(failure)
        except Exception:
            log.exception("Could not finish the work after a scan")


def recheck(job_id, saved):
    """Measure one saved result again and replace it in the inventory."""
    if not scan_lock.acquire(blocking=False):
        raise RuntimeError("A scan is active. Try again when it finishes.")
    try:
        check_media()
        engine.reload_config()
        for name in str(saved.get("files", "")).split(" | "):
            engine.forget(name)
        key = str(saved.get("rating_key", ""))
        if key:
            movie = engine.plex_get(f"/library/metadata/{int(key)}?includeGuids=1").find("Video")
            versions = movie.findall("Media") if movie is not None else []
            index = int(saved.get("version") or 1)
            if index > len(versions):
                raise RuntimeError("Plex no longer lists this version. Run a full scan.")
            row = measure(movie, versions[index - 1], index, saved.get("library", ""))
        else:
            row = measure_unindexed(saved["files"])
        old = validations.identity(saved)
        with store.connect() as db:
            for item in db.execute(
                "SELECT id, payload FROM results WHERE job_id=?", (job_id,)
            ).fetchall():
                if validations.identity(json.loads(item["payload"])) == old:
                    db.execute(
                        "UPDATE results SET payload=? WHERE id=?",
                        (json.dumps(row), item["id"]),
                    )
            store.record(db, validations.identity(row), "Checked again", row["note"], key)
        return row
    finally:
        scan_lock.release()
