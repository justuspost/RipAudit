import json
import sqlite3
from datetime import datetime, timezone

import paths


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def connect():
    database = paths.state_file()
    database.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(database, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=30000")
    return db


def initialize():
    with connect() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                movie_limit INTEGER NOT NULL DEFAULT 0,
                completed INTEGER NOT NULL DEFAULT 0,
                current_title TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS results (
                id INTEGER PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs(id),
                created_at TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS results_job
                ON results(job_id, id);
            CREATE TABLE IF NOT EXISTS validations (
                identity TEXT PRIMARY KEY,
                validated_at TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                year TEXT NOT NULL DEFAULT '',
                version TEXT NOT NULL DEFAULT '',
                fingerprint TEXT NOT NULL DEFAULT ''
            );
            """
        )
        db.execute(
            """
            UPDATE jobs
            SET status='interrupted', finished_at=?
            WHERE status IN ('queued', 'running', 'cancelling')
            """,
            (timestamp(),),
        )


def save_result(job_id, row):
    with connect() as db:
        db.execute(
            "INSERT INTO results(job_id, created_at, payload) VALUES (?, ?, ?)",
            (job_id, timestamp(), json.dumps(row)),
        )
