"""The latest completed scan, with current limits and decisions applied."""

import json

import job_store
import preferences
import rules
import validations


def decode(payload):
    try:
        row = json.loads(payload)
        if not isinstance(row, dict):
            raise ValueError
        return row
    except (ValueError, TypeError):
        return {
            "title": "Unreadable saved result",
            "status": "DATA_ERROR",
            "note": "The stored result could not be decoded.",
        }


def evaluate(saved_rows):
    thresholds = preferences.load()["thresholds"]
    known = rules.context()
    checked = validations.validated_ids()
    rows = []
    for saved in saved_rows:
        row = rules.apply(saved, thresholds, known)
        row["validated"] = row["identity"] in checked
        rows.append(row)
    return rows


def saved_results():
    with job_store.connect() as db:
        job = db.execute(
            "SELECT id, finished_at FROM jobs WHERE status='completed' AND movie_limit=0 "
            "ORDER BY finished_at DESC, created_at DESC LIMIT 1"
        ).fetchone()
        if job is None:
            return None, []
        rows = [
            decode(row["payload"])
            for row in db.execute(
                "SELECT payload FROM results WHERE job_id=? ORDER BY id", (job["id"],)
            )
        ]
    return dict(job), rows


def load():
    job, rows = saved_results()
    return job, evaluate(rows)


def find(identity):
    """Return the scan, the saved row and the evaluated row."""
    job, rows = saved_results()
    for row in rows:
        if validations.identity(row) == identity:
            return job, row, evaluate([row])[0]
    return job, None, None
