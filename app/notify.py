"""Send one message per scan that finds newly short files."""

import json
import logging
import time
import urllib.request
from datetime import datetime

import connections
import inventory
import job_store
import preferences

log = logging.getLogger("ripaudit")
MAX_ATTEMPTS = 5
LISTED = 20


def deliver(settings, title, body, priority="default"):
    if settings["kind"] == "ntfy":
        headers = {"Title": title, "Priority": priority, "Tags": "film_frames"}
        data = body.encode()
    else:
        headers = {"Content-Type": "application/json"}
        data = json.dumps(
            {
                "title": title,
                "message": body,
                "priority": priority,
                "content": f"{title}\n{body}"[:1900],
            }
        ).encode()
    if settings["token"]:
        headers["Authorization"] = "Bearer " + settings["token"]
    request = urllib.request.Request(settings["url"], data=data, headers=headers, method="POST")
    connections.fetch(
        connections.local_http, request, "The notification service", timeout=15, attempts=1
    )


def short_files():
    _job, rows = inventory.load()
    return [row for row in rows if row["status"] == "SHORT_REVIEW" and not row["validated"]]


def mark_seen(rows):
    with job_store.connect() as db:
        db.executemany(
            "INSERT OR IGNORE INTO seen(identity, seen_at) VALUES (?, ?)",
            [(row["identity"], job_store.timestamp()) for row in rows],
        )


def baseline():
    """Turning notifications on should not report the whole backlog."""
    mark_seen(short_files())


def queue(key, title, body, priority="default"):
    with job_store.connect() as db:
        db.execute(
            "INSERT OR IGNORE INTO notices(key, title, body, priority, status, created_at) "
            "VALUES (?, ?, ?, ?, 'pending', ?)",
            (key, title, body, priority, job_store.timestamp()),
        )


def describe(row, full_paths):
    year = f" ({row['year']})" if row.get("year") else ""
    line = (
        f"{row.get('title', '')}{year}: {float(row['actual_minutes']):.0f} of "
        f"{float(row['expected_minutes']):.0f} minutes"
    )
    return f"{line}\n  {row.get('files', '')}" if full_paths else line


def collect():
    settings = preferences.load()["notify"]
    with job_store.connect() as db:
        seen = {row["identity"] for row in db.execute("SELECT identity FROM seen")}
    fresh = [row for row in short_files() if row["identity"] not in seen]
    if not fresh:
        return 0
    fresh.sort(key=lambda row: -row["short_by_minutes"])
    lines = [describe(row, settings["full_paths"]) for row in fresh[:LISTED]]
    if len(fresh) > LISTED:
        lines.append(f"and {len(fresh) - LISTED} more")
    noun = "file is" if len(fresh) == 1 else "files are"
    queue(
        "short:" + job_store.timestamp(),
        f"RipAudit: {len(fresh)} {noun} too short",
        "\n".join(lines),
        "high",
    )
    mark_seen(fresh)
    return len(fresh)


def after_scan():
    job_store.put("scan_failure_reported", False)
    settings = preferences.load()["notify"]
    if settings["kind"] == "none":
        return
    if not settings["digest"]:
        collect()
    send_pending()


def scan_failed(reason):
    """Report the first failure, then stay quiet until a scan completes."""
    if preferences.load()["notify"]["kind"] == "none":
        return
    if job_store.get("scan_failure_reported", False):
        return
    job_store.put("scan_failure_reported", True)
    queue("failed:" + job_store.timestamp(), "RipAudit: scan failed", reason)
    send_pending()


def send_pending(now=None):
    now = now or time.time()
    settings = preferences.load()["notify"]
    if settings["kind"] == "none":
        return
    with job_store.connect() as db:
        waiting = db.execute(
            "SELECT * FROM notices WHERE status='pending' AND next_at<=? ORDER BY created_at",
            (now,),
        ).fetchall()
    for item in waiting:
        attempts = item["attempts"] + 1
        status, problem, next_at, sent_at = "sent", "", 0, job_store.timestamp()
        try:
            deliver(settings, item["title"], item["body"], item["priority"])
        except connections.RemoteError as error:
            problem, sent_at = str(error), None
            rejected = error.code is not None and error.code < 500 and error.code != 429
            status = "failed" if rejected or attempts >= MAX_ATTEMPTS else "pending"
            next_at = now + 60 * 4 ** (attempts - 1)
            log.warning("Notification not delivered: %s", problem)
        with job_store.connect() as db:
            db.execute(
                "UPDATE notices SET status=?, attempts=?, error=?, next_at=?, sent_at=? "
                "WHERE key=?",
                (status, attempts, problem, next_at, sent_at, item["key"]),
            )


def tick(now=None):
    settings = preferences.load()["notify"]
    if settings["kind"] == "none":
        return
    now = now or datetime.now().astimezone()
    today = now.date().isoformat()
    if (
        settings["digest"]
        and now.hour >= settings["digest_hour"]
        and job_store.get("digest_day") != today
    ):
        job_store.put("digest_day", today)
        collect()
    send_pending()
