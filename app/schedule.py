import json
import os
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import job_store
import paths
import settings_store

MAX_HOURS = 8760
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
    if (
        isinstance(hours, bool)
        or not isinstance(hours, int)
        or hours < 0
        or hours > MAX_HOURS
    ):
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
    destination = paths.schedule_file()
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, indent=2) + "\n"
    descriptor, name = tempfile.mkstemp(
        prefix=".schedule-", suffix=".tmp", dir=destination.parent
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
    return payload


def parse_time(value):
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def last_full_scan_started():
    with job_store.connect() as db:
        row = db.execute(
            """
            SELECT started_at, created_at FROM jobs
            WHERE movie_limit=0
            ORDER BY created_at DESC
            LIMIT 1
            """
        ).fetchone()
    if row is None:
        return None
    return parse_time(row["started_at"] or row["created_at"])


def next_due(now, hours, last_started, saved_at):
    if hours <= 0:
        return None
    anchor = last_started or parse_time(saved_at) or now
    return anchor + timedelta(hours=hours)


def due(now=None):
    now = now or datetime.now(timezone.utc)
    current = load()
    return next_due(
        now,
        current["interval_hours"],
        last_full_scan_started(),
        current["saved_at"],
    )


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
    now = now or datetime.now(timezone.utc)
    hours = load()["interval_hours"]
    if hours <= 0:
        return "Timer is off. A full scan runs only when you start one."
    moment = due(now)
    if moment is None or moment <= now:
        return (
            f"Every {hours_words(hours)}. A full scan is due and will start "
            "within a minute if none is running."
        )
    when = moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return (
        f"Every {hours_words(hours)}. Next full scan in "
        f"{remaining_words(moment - now)} ({when})."
    )


def tick(start, now=None):
    now = now or datetime.now(timezone.utc)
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


def loop():
    while not stop.is_set():
        try:
            import worker

            tick(worker.start_job)
        except Exception:
            pass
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
