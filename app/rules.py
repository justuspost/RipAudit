"""Turn a saved measurement into a result.

This runs when a page is shown, not when the file is scanned, so changing a
limit, a disc runtime or a TMDB match takes effect without measuring again.
"""

import math

import job_store
import validations

# TMDB lists whole minutes, so a smaller difference is only rounding.
TMDB_ROUNDING = 1.0
FIXED = {"PLEX_ERROR", "NO_MEDIA", "DATA_ERROR"}


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def files_key(row):
    """A disc runtime follows the file path, so it survives a new rip."""
    value = row.get("files") or ""
    return " | ".join(map(str, value)) if isinstance(value, list) else str(value)


def length_words(minutes):
    whole = round(minutes)
    return f"{whole // 60}:{whole % 60:02d} ({whole} {'minute' if whole == 1 else 'minutes'})"


def limits(expected, thresholds, source):
    """The smaller of the minute and percent limits applies.

    A fixed allowance alone would hide a large loss in a short film.
    """

    def smaller(name):
        return min(
            thresholds[name + "_minutes"],
            expected * thresholds[name + "_percent"] / 100,
        )

    floor = TMDB_ROUNDING if source == "TMDB" else 0
    return max(smaller("short"), floor), max(smaller("long"), floor)


def context():
    with job_store.connect() as db:
        return {
            "overrides": {row["files"]: dict(row) for row in db.execute("SELECT * FROM overrides")},
            "matches": {
                row["rating_key"]: row["movie_id"] for row in db.execute("SELECT * FROM matches")
            },
            "tmdb": {row["movie_id"]: dict(row) for row in db.execute("SELECT * FROM tmdb_cache")},
        }


def apply(saved, thresholds, known):
    row = dict(saved)
    row["identity"] = validations.identity(saved)
    status = row.get("status", "")
    note = str(row.get("note") or "")
    if status == "FILE_CHECK_ERROR" and "RECENT_FILE_DEFERRED" in note:
        status = "PENDING"
    actual = number(row.get("actual_minutes"))
    expected = number(row.get("expected_minutes"))
    source = "TMDB" if expected else ""
    match = known["matches"].get(str(row.get("rating_key", "")))
    if match and str(row.get("rating_key", "")):
        movie = known["tmdb"].get(match, {})
        expected = number(movie.get("minutes"))
        source = "TMDB" if expected else ""
        row["tmdb_id"] = match
        row["tmdb_title"] = movie.get("title", "")
        row["tmdb_year"] = movie.get("year", "")
        row["manual_match"] = True
    override = known["overrides"].get(files_key(row))
    if override:
        expected = override["minutes"]
        source = "Disc"
        row["override_note"] = override["note"]
    row["expected_minutes"] = round(expected, 2) if expected else ""
    row["expected_source"] = source
    row["reason"] = ""
    row["short_by_minutes"] = ""
    warned = bool(row.get("probe_warning")) or "FFprobe reported warnings" in note

    if status in FIXED or status == "PENDING" or actual is None:
        row["status"] = status
        return row
    if not expected:
        if status not in ("TMDB_LOOKUP_ERROR", "NOT_IN_PLEX") or match:
            status = "NO_EXPECTED_RUNTIME"
        row["status"] = status
        return row

    gap = expected - actual
    row["short_by_minutes"] = round(gap, 2)
    short, long = limits(expected, thresholds, source)
    if gap > short:
        status = "SHORT_REVIEW"
        row["reason"] = (
            f"{gap:.1f} minutes short of the expected {length_words(expected)}. "
            f"The limit for this title is {short:.1f}."
        )
    elif -gap > long:
        status = "LONG_OR_DIFFERENT_CUT"
        row["reason"] = (
            f"{-gap:.1f} minutes over the expected {length_words(expected)}. "
            f"The limit for this title is {long:.1f}."
        )
    elif warned:
        status = "PROBE_WARNING_REVIEW"
    else:
        status = "NO_RUNTIME_ISSUE"
    if row.get("edition") and source == "TMDB" and row["reason"]:
        row["reason"] += (
            f" Plex lists the edition as {row['edition']}; "
            "TMDB's runtime may describe a different cut."
        )
    row["status"] = status
    return row
