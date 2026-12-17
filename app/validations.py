import hashlib

import job_store


def fingerprint_of(row):
    value = row.get("file_fingerprint") or row.get("files") or ""
    if isinstance(value, list):
        value = " | ".join(str(item) for item in value)
    return str(value)


def identity(row):
    basis = "\n".join(
        [
            str(row.get("rating_key", "")),
            str(row.get("version", "")),
            fingerprint_of(row),
        ]
    )
    return hashlib.sha256(basis.encode()).hexdigest()


def validated_ids():
    with job_store.connect() as db:
        rows = db.execute("SELECT identity FROM validations").fetchall()
    return {row["identity"] for row in rows}


def set_validated(row):
    with job_store.connect() as db:
        db.execute(
            """
            INSERT INTO validations(
                identity, validated_at, title, year, version, fingerprint
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(identity) DO UPDATE SET
                validated_at=excluded.validated_at,
                title=excluded.title,
                year=excluded.year,
                version=excluded.version,
                fingerprint=excluded.fingerprint
            """,
            (
                identity(row),
                job_store.timestamp(),
                str(row.get("title", ""))[:300],
                str(row.get("year", ""))[:16],
                str(row.get("version", ""))[:32],
                fingerprint_of(row)[:2000],
            ),
        )


def clear_validated(row):
    with job_store.connect() as db:
        db.execute(
            "DELETE FROM validations WHERE identity=?",
            (identity(row),),
        )
