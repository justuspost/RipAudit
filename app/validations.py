import hashlib

import job_store


def fingerprint_of(row):
    value = row.get("file_fingerprint") or row.get("files") or ""
    if isinstance(value, list):
        value = " | ".join(str(item) for item in value)
    return str(value)


def identity(row):
    # Saved checks from earlier releases are stored under this value.
    # Changing how it is built would silently discard them.
    basis = "\n".join(
        [
            str(row.get("rating_key", "")),
            str(row.get("version", "")),
            fingerprint_of(row),
        ]
    )
    return hashlib.sha256(basis.encode("utf-8", "surrogatepass")).hexdigest()


def validated_ids():
    with job_store.connect() as db:
        rows = db.execute("SELECT identity FROM validations").fetchall()
    return {row["identity"] for row in rows}


def get(key):
    with job_store.connect() as db:
        row = db.execute("SELECT * FROM validations WHERE identity=?", (key,)).fetchone()
    return dict(row) if row else None


def set_validated(row, note=""):
    key = identity(row)
    with job_store.connect() as db:
        db.execute(
            """
            INSERT INTO validations(
                identity, validated_at, title, year, version, fingerprint, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(identity) DO UPDATE SET
                validated_at=excluded.validated_at,
                note=excluded.note
            """,
            (
                key,
                job_store.timestamp(),
                str(row.get("title", ""))[:300],
                str(row.get("year", ""))[:16],
                str(row.get("version", ""))[:32],
                fingerprint_of(row)[:2000],
                note[:500],
            ),
        )
        job_store.record(db, key, "Marked good to go", note, row.get("rating_key", ""))


def clear_validated(row):
    key = identity(row)
    with job_store.connect() as db:
        done = db.execute("DELETE FROM validations WHERE identity=?", (key,))
        if done.rowcount:
            job_store.record(db, key, "Good to go removed", "", row.get("rating_key", ""))
