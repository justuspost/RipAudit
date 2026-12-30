import json
import logging
import os
import threading
from datetime import UTC, datetime, timedelta

import files
import job_store
import notify
import paths
import settings_store

log = logging.getLogger("ripaudit")
MAX_HOURS = 8760
NEW_INSTALL_HOURS = 6
RETRY = timedelta(hours=1)
stop = threading.Event()
started = False
start_lock = threading.Lock()


def parse_hours(value):
    text = str(value).strip()
    if not text.isdigit():
        raise ValueError("Enter a whole number of hours from 0 to 8760")
    hours = int(text)
    if hours > MAX_HOURS:
        raise ValueError("Enter a whole number of hours from 0 to 8760")
    return hours


def configured():
    return paths.schedule_file().is_file()


def load():
    path = paths.schedule_file()
    if not path.is_file():
        return {"interval_hours": 0, "saved_at": ""}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {"interval_hours": 0, "saved_at": ""}
    hours = data.get("interval_hours", 0)
    saved_at = data.get("saved_at", "")
    if isinstance(hours, bool) or not isinstance(hours, int) or hours < 0 or hours > MAX_HOURS:
        hours = 0
    if not isinstance(saved_at, str):
        saved_at = ""
    return {"interval_hours": hours, "saved_at": saved_at}


def save(hours):
    if isinstance(hours, bool) or not isinstance(hours, int):
        raise ValueError("Enter a whole number of hours from 0 to 8760")
    if hours < 0 or hours > MAX_HOURS:
        raise ValueError("Enter a whole number of hours from 0 to 8760")
    payload = {"interval_hours": hours, "saved_at": job_store.timestamp()}
    files.write_json(paths.schedule_file(), payload, ".schedule-")
    return payload


def parse_time(value):
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def last_scan():
    with job_store.connect() as db:
        row = db.execute(
            "SELECT status, started_at, created_at, finished_at FROM jobs "
            "WHERE movie_limit=0 ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


def due(now=None):
    now = now or datetime.now(UTC)
    current = load()
    if current["interval_hours"] <= 0:
        return None
    interval = timedelta(hours=current["interval_hours"])
    last = last_scan()
    if last is None:
        return (parse_time(current["saved_at"]) or now) + interval
    # A scan that did not finish is not a reason to wait a whole interval.
    if last["status"] in ("failed", "interrupted") and last["finished_at"]:
        return parse_time(last["finished_at"]) + min(interval, RETRY)
    return parse_time(last["started_at"] or last["created_at"]) + interval


def resume(start, now=None):
    """Restart a scan that this start of the container cut short."""
    now = now or datetime.now(UTC)
    with job_store.connect() as db:
        recent = db.execute(
            "SELECT status, finished_at FROM jobs WHERE movie_limit=0 "
            "ORDER BY created_at DESC LIMIT 3"
        ).fetchall()
    if not recent or recent[0]["status"] != "interrupted" or not settings_store.ready():
        return False
    if now - parse_time(recent[0]["finished_at"]) > timedelta(minutes=10):
        return False
    if len(recent) == 3 and all(row["status"] == "interrupted" for row in recent):
        log.warning("Three scans in a row were interrupted; not restarting another.")
        return False
    log.info("Restarting the scan that was interrupted by the last shutdown.")
    try:
        start(0)
    except RuntimeError:
        return False
    return True


def hours_words(hours):
    return "1 hour" if hours == 1 else f"{hours} hours"


def remaining_words(delta):
    total = max(0, int(delta.total_seconds()))
    hours, minutes = divmod(total // 60, 60)
    hour_text = "1 hour" if hours == 1 else f"{hours} hours"
    minute_text = "1 minute" if minutes == 1 else f"{minutes} minutes"
    if hours and minutes:
        return f"{hour_text} {minute_text}"
    if hours:
        return hour_text
    if minutes:
        return minute_text
    return "less than a minute"


def status_text(now=None):
    now = now or datetime.now(UTC)
    hours = load()["interval_hours"]
    if hours <= 0:
        return "Timer is off. A full scan runs only when you start one."
    moment = due(now)
    if moment is None or moment <= now:
        return (
            f"Every {hours_words(hours)}. A full scan is due and will start "
            "within a minute if none is running."
        )
    when = moment.astimezone().strftime("%Y-%m-%d %H:%M")
    return (
        f"Every {hours_words(hours)}. Next full scan in {remaining_words(moment - now)} ({when})."
    )


def tick(start, now=None):
    now = now or datetime.now(UTC)
    if load()["interval_hours"] <= 0:
        return False
    moment = due(now)
    if moment is None or now < moment:
        return False
    if not settings_store.ready():
        return False
    try:
        start(0)
    except RuntimeError:
        return False
    return True


def attempt(job, *arguments):
    try:
        return job(*arguments)
    except Exception:
        log.exception("Background work failed")
        return None


def loop():
    import worker

    attempt(resume, worker.start_job)
    filled = False
    while not stop.is_set():
        if not filled:
            filled = attempt(worker.fill_quality) is not False
        attempt(tick, worker.start_job)
        attempt(notify.tick)
        if stop.wait(60):
            return


def start():
    global started
    if os.environ.get("RIPAUDIT_TIMER") == "0":
        return
    with start_lock:
        if started:
            return
        stop.clear()
        threading.Thread(target=loop, name="scan-timer", daemon=True).start()
        started = True


def stop_timer():
    stop.set()
