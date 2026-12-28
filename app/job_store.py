import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime

import paths

log = logging.getLogger("ripaudit")

KEEP_SCANS = 10
KEEP_BACKUPS = 3

# Releases up to 0.2.3 have no recorded schema version, so BASE must stay
# compatible with their databases. Add later changes to MIGRATIONS only, keep
# them additive, and never edit an entry that has been released: that is what
# lets the container update in place and roll back to the previous image.
BASE = """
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
CREATE INDEX IF NOT EXISTS results_job ON results(job_id, id);
CREATE TABLE IF NOT EXISTS validations (
    identity TEXT PRIMARY KEY,
    validated_at TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    year TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL DEFAULT ''
);
"""

MIGRATIONS = [
    (
        1,
        [
            "ALTER TABLE validations ADD COLUMN note TEXT NOT NULL DEFAULT ''",
            """CREATE TABLE probe_cache (
                path TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                payload TEXT NOT NULL,
                probed_at TEXT NOT NULL
            )""",
            """CREATE TABLE tmdb_cache (
                movie_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                year TEXT NOT NULL DEFAULT '',
                minutes REAL,
                fetched_at TEXT NOT NULL
            )""",
            """CREATE TABLE imdb_cache (
                imdb_id TEXT PRIMARY KEY,
                movie_id TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            )""",
            """CREATE TABLE overrides (
                files TEXT PRIMARY KEY,
                minutes REAL NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                saved_at TEXT NOT NULL
            )""",
            """CREATE TABLE matches (
                rating_key TEXT PRIMARY KEY,
                movie_id TEXT NOT NULL,
                saved_at TEXT NOT NULL
            )""",
            """CREATE TABLE history (
                id INTEGER PRIMARY KEY,
                at TEXT NOT NULL,
                identity TEXT NOT NULL,
                rating_key TEXT NOT NULL DEFAULT '',
                action TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT ''
            )""",
            "CREATE INDEX history_identity ON history(identity, id)",
            "CREATE INDEX history_movie ON history(rating_key, id)",
            """CREATE TABLE sessions (
                token_hash TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                expires_at REAL NOT NULL
            )""",
            """CREATE TABLE notices (
                key TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                priority TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_at REAL NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                sent_at TEXT
            )""",
            "CREATE TABLE seen (identity TEXT PRIMARY KEY, seen_at TEXT NOT NULL)",
            "CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        ],
    ),
]
SCHEMA_VERSION = MIGRATIONS[-1][0]


def timestamp():
    return datetime.now(UTC).isoformat()


@contextmanager
def connect():
    """One short transaction. sqlite3's own context manager never closes."""
    database = paths.state_file()
    database.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(database, timeout=30)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        with db:
            yield db
    finally:
        db.close()


def backup(version):
    """Copy the database beside itself before its schema changes."""
    source = paths.state_file()
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    target = source.with_name(f"{source.name}.before-v{version}-{stamp}.bak")
    reader = sqlite3.connect(source, timeout=30)
    writer = sqlite3.connect(target)
    try:
        reader.backup(writer)
    finally:
        writer.close()
        reader.close()
    os.chmod(target, 0o600)
    copies = sorted(source.parent.glob(source.name + ".before-v*.bak"))
    for old in sorted(copies, key=lambda item: item.stat().st_mtime)[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)
    return target


def migrate():
    existing = paths.state_file().is_file()
    with connect() as db:
        db.execute("PRAGMA journal_mode=WAL")
        current = db.execute("PRAGMA user_version").fetchone()[0]
        db.executescript(BASE)
    if current >= SCHEMA_VERSION:
        return
    if existing:
        log.info("Database backed up to %s", backup(SCHEMA_VERSION))
    for version, statements in MIGRATIONS:
        if version <= current:
            continue
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for statement in statements:
                db.execute(statement)
            db.execute(f"PRAGMA user_version={int(version)}")
        log.info("Database schema is now version %s", version)


def initialize():
    migrate()
    with connect() as db:
        db.execute(
            "UPDATE jobs SET status='interrupted', finished_at=? "
            "WHERE status IN ('queued', 'running', 'cancelling')",
            (timestamp(),),
        )


def prune():
    """Keep results for recent scans. The scan list itself is kept."""
    with connect() as db:
        db.execute(
            """
            DELETE FROM results WHERE job_id NOT IN (
                SELECT id FROM (
                    SELECT id FROM jobs WHERE status='completed' AND movie_limit=0
                    ORDER BY finished_at DESC, created_at DESC LIMIT ?
                )
                UNION
                SELECT id FROM (SELECT id FROM jobs ORDER BY created_at DESC LIMIT ?)
            )
            """,
            (KEEP_SCANS, KEEP_SCANS),
        )


def get(key, default=None):
    with connect() as db:
        row = db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def put(key, value):
    with connect() as db:
        db.execute(
            "INSERT INTO kv(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )


def record(db, identity, action, detail="", rating_key=""):
    db.execute(
        "INSERT INTO history(at, identity, rating_key, action, detail) VALUES (?, ?, ?, ?, ?)",
        (timestamp(), identity, str(rating_key), action, str(detail)[:1000]),
    )
