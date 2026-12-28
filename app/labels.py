"""What each result is called, and the explanation shown when it is hovered."""

import preferences
from web import text

GAPS = ("SHORT_REVIEW", "SLIGHTLY_SHORT", "LONG_OR_DIFFERENT_CUT")
NOT_FOUND = ("NO_EXPECTED_RUNTIME", "NOT_IN_PLEX")
PASS = ("NO_RUNTIME_ISSUE",)

LABELS = {
    "SHORT_REVIEW": "Too short",
    "SLIGHTLY_SHORT": "Slightly short",
    "LONG_OR_DIFFERENT_CUT": "Too long",
    "NO_RUNTIME_ISSUE": "No runtime issue",
    "NO_EXPECTED_RUNTIME": "Expected runtime unavailable",
    "NOT_IN_PLEX": "Not in Plex",
    "PENDING": "Waiting for file to settle",
    "PROBE_WARNING_REVIEW": "Probe warning",
    "FILE_CHECK_ERROR": "File-check error",
    "TMDB_LOOKUP_ERROR": "TMDB lookup error",
    "PLEX_ERROR": "Plex metadata error",
    "NO_MEDIA": "No media",
    "DATA_ERROR": "Unreadable saved result",
}
GROUPS = {
    "SHORT_REVIEW": "These files are short enough to check the rip again.",
    "SLIGHTLY_SHORT": (
        "A smaller difference. Trimmed credits and faster PAL discs are common causes."
    ),
    "LONG_OR_DIFFERENT_CUT": (
        "Longer than expected. Often a different cut or the wrong expected runtime. "
        "These can still be marked good."
    ),
}
FILE_NOTES = {
    "FILE_MISSING": "Plex lists this file, but it is not at this path in the media folder.",
    "PATH_OUTSIDE_MEDIA_MOUNT": (
        "Plex reports a path outside this container's media folder. Add a path mapping in Settings."
    ),
    "RECENT_FILE_DEFERRED": "The file changed recently. A later scan will measure it.",
    "FILE_CHANGED_DURING_CHECK": "The file changed while it was being measured.",
    "PROBE_TIMEOUT": "FFprobe did not finish in time.",
    "PROBE_FAILED": "FFprobe could not read the file",
    "INVALID_DURATION": "The file does not record a usable length.",
    "NO_FILE_PATH": "Plex did not give a file path.",
    "FILE_UNREADABLE": (
        "RipAudit could not open the file. Check that the container's user and group can read it"
    ),
}


def note_words(note):
    """Plain words for a saved code, keeping any detail that follows it."""
    code, colon, detail = str(note or "").partition(": ")
    if code not in FILE_NOTES:
        return str(note or "")
    return FILE_NOTES[code] + (f": {detail}" if colon else "")


def explain(status, limits=None):
    limits = limits or preferences.load()["thresholds"]

    def allowed(name):
        return (
            f"{limits[name + '_minutes']:g} minutes or {limits[name + '_percent']:g} "
            "percent of the expected runtime, whichever is smaller"
        )

    return {
        "SHORT_REVIEW": (
            f"The file is short by more than {allowed('high')}. Check the rip. "
            "This is not proof the rip is incomplete."
        ),
        "SLIGHTLY_SHORT": (
            f"The file is short by more than {allowed('short')}, but not enough to be "
            "listed as too short."
        ),
        "LONG_OR_DIFFERENT_CUT": (
            f"The file is long by more than {allowed('long')}. This is often a "
            "different cut or the wrong expected runtime, not the same problem as a "
            "short rip."
        ),
        "NO_RUNTIME_ISSUE": (
            "The measured runtime is within your limits. This is not proof the rip is complete."
        ),
        "NO_EXPECTED_RUNTIME": (
            "No expected runtime is available from TMDB. The movie may be unmatched, or "
            "TMDB may not list a runtime. The file is not missing from the archive."
        ),
        "NOT_IN_PLEX": (
            "This movie file is in a library folder, but Plex does not list it. It was "
            "measured, but there is nothing to compare it with yet."
        ),
        "PENDING": (
            "The file changed recently and may still be copying. A later scan will measure it."
        ),
        "PROBE_WARNING_REVIEW": (
            "The runtime is within your limits, but FFprobe reported a problem while "
            "reading the file."
        ),
        "FILE_CHECK_ERROR": (
            "The file could not be measured. It may be missing, outside the media "
            "folder, or unreadable by FFprobe."
        ),
        "TMDB_LOOKUP_ERROR": "TMDB could not be reached or did not answer for this title.",
        "PLEX_ERROR": "Plex did not return metadata for this movie.",
        "NO_MEDIA": "Plex returned the movie but no media file.",
        "DATA_ERROR": "The saved result could not be read.",
    }.get(status, "This result does not match a known review category.")


def category(status):
    if status in GAPS:
        return "gaps"
    if status in NOT_FOUND:
        return "not-found"
    return "pass" if status in PASS else "errors"


def pill_class(status):
    if status == "SHORT_REVIEW":
        return "short"
    neutral = GAPS + NOT_FOUND + PASS + ("PENDING", "NO_MEDIA")
    return "" if status in neutral else "bad"


def result_mark(row, limits=None):
    status = str(row.get("status") or "")
    details = (row.get("reason"), row.get("probe_warning"), note_words(row.get("note")))
    extra = "".join(f"<p>{text(item)}</p>" for item in details if item)
    return (
        '<span class="result" tabindex="0">'
        f'<span class="pill {pill_class(status)}">'
        f"{text(LABELS.get(status, status or 'Unknown'))}</span>"
        f'<span class="popup" role="tooltip">{text(explain(status, limits))}{extra}</span>'
        "</span>"
    )
