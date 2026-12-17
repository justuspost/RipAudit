import json
import threading
import uuid

import engine
import job_store as store

scan_lock = threading.Lock()


def start_job(limit=0):
    if limit not in (0, 5):
        raise ValueError("Choose a five-movie test or full scan")
    if not scan_lock.acquire(blocking=False):
        raise RuntimeError("A scan is already active")
    job_id = uuid.uuid4().hex
    try:
        with store.connect() as db:
            db.execute(
                "INSERT INTO jobs(id,status,created_at,movie_limit) "
                "VALUES (?,?,?,?)",
                (job_id, "queued", store.timestamp(), limit),
            )
        thread = threading.Thread(
            target=run_job, args=(job_id, limit), daemon=True
        )
        thread.start()
    except Exception:
        scan_lock.release()
        raise
    return job_id


def cancel_job(job_id):
    with store.connect() as db:
        db.execute(
            "UPDATE jobs SET status='cancelling' "
            "WHERE id=? AND status IN ('queued','running')",
            (job_id,),
        )


def stopping(job_id):
    with store.connect() as db:
        row = db.execute(
            "SELECT status FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
    return row is None or row["status"] == "cancelling"


def persist(job_id, row):
    with store.connect() as db:
        db.execute(
            "INSERT INTO results(job_id,created_at,payload) VALUES (?,?,?)",
            (job_id, store.timestamp(), json.dumps(row)),
        )
        db.execute(
            "UPDATE jobs SET completed=completed+1 WHERE id=?",
            (job_id,),
        )


def measure(movie, media, version, job_id):
    files = [part.get("file", "") for part in media.findall("Part")]
    record = dict(
        movie=movie,
        version=version,
        files=files,
        minutes=None,
        warning=False,
        error="",
        tmdb_id="",
        expected=None,
        lookup_error="",
        fingerprint="",
    )
    try:
        if not files or any(not filename for filename in files):
            raise RuntimeError("NO_FILE_PATH")
        durations = []
        fingerprints = []
        for filename in files:
            if stopping(job_id):
                return None
            minutes, warning, size, mtime_ns = engine.probe_minutes(filename)
            durations.append(minutes)
            record["warning"] |= warning
            fingerprints.append(f"{filename}|{size}|{mtime_ns}")
        record["minutes"] = sum(durations)
        record["fingerprint"] = " || ".join(fingerprints)
    except Exception as error:
        record["error"] = (
            str(error) if isinstance(error, RuntimeError) else type(error).__name__
        )
    if stopping(job_id):
        return None
    try:
        movie_id, expected = engine.expected_minutes(movie)
        record.update(tmdb_id=movie_id, expected=expected)
    except Exception as error:
        record["lookup_error"] = type(error).__name__
    return engine.report_row(record)


def run_job(job_id, limit):
    final_status = "completed"
    failure = ""
    try:
        with store.connect() as db:
            db.execute(
                "UPDATE jobs SET status='running',started_at=? "
                "WHERE id=? AND status='queued'",
                (store.timestamp(), job_id),
            )
        engine.reload_config()
        engine.args.limit = limit
        engine.runtime_cache.clear()
        for entry in engine.movie_entries():
            if stopping(job_id):
                break
            title = entry.get("title", "")
            with store.connect() as db:
                db.execute(
                    "UPDATE jobs SET current_title=? WHERE id=?",
                    (title, job_id),
                )
            key = entry.get("ratingKey", "")
            try:
                movie = engine.plex_get(
                    f"/library/metadata/{int(key)}?includeGuids=1"
                ).find("Video")
                if movie is None:
                    raise ValueError("Missing movie metadata")
            except Exception:
                persist(
                    job_id,
                    dict(
                        title=title,
                        rating_key=key,
                        status="PLEX_ERROR",
                        note="Metadata unavailable",
                    ),
                )
                continue
            versions = movie.findall("Media")
            if not versions:
                persist(
                    job_id,
                    dict(
                        title=title,
                        rating_key=key,
                        status="NO_MEDIA",
                        note="Plex returned no media",
                    ),
                )
            for index, media in enumerate(versions, 1):
                if stopping(job_id):
                    break
                row = measure(movie, media, index, job_id)
                if row is not None:
                    persist(job_id, row)
        if stopping(job_id):
            final_status = "cancelled"
    except Exception as error:
        final_status = "failed"
        failure = type(error).__name__
    finally:
        try:
            with store.connect() as db:
                db.execute(
                    "UPDATE jobs SET status=?,finished_at=?,error=?,"
                    "current_title='' WHERE id=?",
                    (final_status, store.timestamp(), failure, job_id),
                )
        finally:
            scan_lock.release()
