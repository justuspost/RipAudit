import re

import audit_views
import connections
import engine
import inventory
import job_store
import preferences
import quality
import rules
import validations
import web
import worker
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from labels import note_words, result_mark
from web import text

DONE = {
    "runtime": "Disc runtime saved.",
    "runtime-cleared": "Disc runtime removed. TMDB is used again.",
    "match": "TMDB match saved.",
    "match-cleared": "TMDB match removed. The match from Plex is used again.",
    "checked": "The file was measured again.",
}
CLEAR = (
    '<button class="secondary" type="submit" name="clear" value="1" formnovalidate>Remove</button>'
)


def parse_runtime(value):
    """Accept minutes (122 or 122.5), h:mm or h:mm:ss."""
    clock = re.fullmatch(r"(\d{1,2}):([0-5]\d)(?::([0-5]\d))?", value, re.ASCII)
    if clock:
        minutes = int(clock[1]) * 60 + int(clock[2]) + int(clock[3] or 0) / 60
    elif re.fullmatch(r"\d{1,4}(\.\d{1,2})?", value, re.ASCII):
        minutes = float(value)
    else:
        raise ValueError("Enter the runtime as minutes, such as 122, or as 2:02.")
    if not 1 <= minutes <= 1440:
        raise ValueError("The runtime must be between 1 minute and 24 hours.")
    return round(minutes, 2)


def parse_tmdb(value):
    found = re.fullmatch(
        r"(?:https?://(?:www\.)?themoviedb\.org/movie/)?(\d{1,9})(?:[-/?#].*)?",
        value,
        re.ASCII,
    )
    if not found:
        raise ValueError("Enter a TMDB movie ID or its themoviedb.org/movie address.")
    return found[1]


def fact(label, value):
    return f"<dt>{label}</dt><dd>{text(value)}</dd>" if value else ""


def panel(title, lead, body, action=""):
    if action:
        body = (
            f'<form class="panel" method="post" action="{action}">{web.csrf_field()}{body}</form>'
        )
    else:
        body = f'<div class="panel">{body}</div>'
    lead = f'<p class="lead">{lead}</p>' if lead else ""
    return f'<section class="setting"><div><h2>{title}</h2>{lead}</div>{body}</section>'


def tmdb_fact(row):
    if not row.get("tmdb_id"):
        return ""
    number = text(row["tmdb_id"])
    named = text(row.get("tmdb_title") or f"TMDB {number}")
    how = "chosen by you" if row.get("manual_match") else row.get("matched_by") or "from Plex"
    return (
        f'<dt>TMDB match</dt><dd><a href="https://www.themoviedb.org/movie/{number}" '
        f'rel="noreferrer noopener" target="_blank">{named}</a>, {text(how)}</dd>'
    )


def file_panel(row, here):
    paths = rules.files_key(row).replace(" | ", "\n")
    source = {"TMDB": "TMDB", "Disc": "the disc runtime you entered"}
    facts = (
        (f"<dt>Path</dt><dd><pre>{text(paths)}</pre></dd>" if paths else "")
        + fact("Library", row.get("library"))
        + fact("Quality", quality.describe(row.get("quality")))
        + fact("Video", row.get("video"))
        + fact("Best audio", ((row.get("quality") or {}).get("audio") or {}).get("label"))
        + fact("Audio languages", ", ".join(row.get("audio") or []))
        + fact("Subtitle languages", ", ".join(row.get("subtitles") or []))
        + fact("Length read from", row.get("duration_source"))
        + fact("Expected runtime from", source.get(row["expected_source"]))
        + tmdb_fact(row)
    )
    return panel(
        "File",
        "",
        f'<dl class="facts">{facts}</dl><form method="post" action="{here}/recheck">'
        f'{web.csrf_field()}<button class="secondary" type="submit">Measure again</button>'
        "</form>",
    )


def check_panel(row, here):
    check = validations.get(row["identity"])
    state = remove = ""
    if check:
        day = web.when(check["validated_at"])
        state = f'<p class="status-line">Marked good to go {day}.</p>'
        remove = (
            '<button class="secondary" type="submit" name="validated" value="0">'
            "Remove the check</button>"
        )
    return panel(
        "Good to go",
        "The check applies to this exact file. If the file changes, it returns to review.",
        f'<input type="hidden" name="identity" value="{row["identity"]}">'
        f'<input type="hidden" name="next" value="{here}">{state}'
        '<label>Note, optional<input name="note" maxlength="500" '
        f'value="{text(check["note"]) if check else ""}"></label>'
        '<div class="inline-actions"><button class="primary" type="submit" name="validated" '
        f'value="1">{"Update note" if check else "Mark good to go"}</button>{remove}</div>',
        "/validations",
    )


def runtime_panel(row, here):
    disc = row["expected_source"] == "Disc"
    value = f"{row['expected_minutes']:g}" if disc else ""
    return panel(
        "Disc runtime",
        "Optional. Use the runtime from the case or from MakeMKV when TMDB describes a "
        "different cut. It stays with this file path, including after a new rip.",
        "<label>Runtime, as minutes or h:mm"
        f'<input name="minutes" required maxlength="8" value="{value}"></label>'
        '<label>Note, optional<input name="note" maxlength="500" '
        f'value="{text(row.get("override_note"))}"></label>'
        '<div class="inline-actions"><button class="primary" type="submit">Save runtime'
        f"</button>{CLEAR if disc else ''}</div>",
        here + "/runtime",
    )


def match_panel(row, here):
    manual = row.get("manual_match")
    return panel(
        "TMDB match",
        "Correct this if Plex matched the wrong movie. It applies to every version of this "
        "movie. Nothing is changed in Plex.",
        '<label>TMDB movie ID or address<input name="movie" required maxlength="200" '
        f'value="{text(row["tmdb_id"]) if manual else ""}"></label>'
        '<div class="inline-actions"><button class="primary" type="submit">Save match'
        f"</button>{CLEAR if manual else ''}</div>",
        here + "/match",
    )


def history_panel(row):
    with job_store.connect() as db:
        events = db.execute(
            "SELECT * FROM history WHERE identity=? OR (rating_key=? AND rating_key!='') "
            "ORDER BY id DESC LIMIT 50",
            (row["identity"], str(row.get("rating_key") or "")),
        ).fetchall()
    if not events:
        return ""
    lines = "".join(
        f"<tr><td>{web.when(item['at'])}</td><td>{text(item['action'])}</td>"
        f"<td>{text(note_words(item['detail']))}</td></tr>"
        for item in events
    )
    return panel("History", "", f"<table>{lines}</table>")


def detail(row, notice="", error="", status=200):
    here = f"/item/{row['identity']}"
    limits = preferences.load()["thresholds"]
    short = row["short_by_minutes"]
    content = (
        '<p class="meta"><a href="/">Gaps</a> · <a href="/inventory">Inventory</a></p>'
        f"<h1>{text(row.get('title') or 'Untitled')}</h1>"
        f'<p class="finding">{audit_views.subtitle(row)}</p>'
        f"{web.banner(notice)}{web.banner(error, bad=True)}"
        '<div class="counts">'
        f'<div class="count"><small>Result</small>{result_mark(row, limits)}</div>'
    )
    for label, value in (
        ("Measured", row.get("actual_minutes")),
        ("Expected", row.get("expected_minutes")),
        ("Difference", -short if short != "" else ""),
    ):
        content += (
            f'<div class="count"><small>{label}</small><span class="num">'
            f"{audit_views.clock(value)}</span><small>{audit_views.minute_words(value)}"
            "</small></div>"
        )
    notes = (row["reason"], row.get("probe_warning"), note_words(row.get("note")))
    content += f'</div><p class="finding">{text(" ".join(filter(None, notes)))}</p>'
    content += file_panel(row, here) + check_panel(row, here)
    if rules.files_key(row):
        content += runtime_panel(row, here)
    if row.get("rating_key"):
        content += match_panel(row, here)
    return web.page(content + history_panel(row), status=status)


def install(app):
    def lookup(identity):
        job, saved, row = inventory.find(identity)
        if saved is None:
            raise HTTPException(status_code=404, detail="Not in the latest full scan")
        return job, saved, row

    def done(identity, flag):
        return RedirectResponse(f"/item/{identity}?done={flag}", status_code=303)

    @app.get("/item/{identity}")
    def item_page(identity: str, request: Request):
        _job, saved, row = inventory.find(identity)
        if saved is None:
            return web.page(
                '<h1>Not in the latest scan</h1><p class="finding">The file changed or was '
                'removed since this link was made. <a href="/inventory">Open the '
                "inventory</a>.</p>",
                status=404,
            )
        notice = DONE.get(request.query_params.get("done", ""), "")
        if request.query_params.get("validated") in ("0", "1"):
            notice = "The good to go check was updated."
        return detail(row, notice)

    @app.post("/item/{identity}/runtime")
    def save_runtime(identity: str, fields=Depends(web.signed_form)):
        _job, saved, row = lookup(identity)
        files = rules.files_key(saved)
        if not files:
            raise HTTPException(status_code=400, detail="This result has no file")
        key = saved.get("rating_key", "")
        if fields.get("clear") == "1":
            with job_store.connect() as db:
                db.execute("DELETE FROM overrides WHERE files=?", (files,))
                job_store.record(db, identity, "Disc runtime removed", "", key)
            return done(identity, "runtime-cleared")
        try:
            minutes = parse_runtime(fields.get("minutes"))
        except ValueError as error:
            return detail(row, error=str(error), status=422)
        note = fields.get("note")[:500]
        with job_store.connect() as db:
            db.execute(
                "INSERT INTO overrides(files, minutes, note, saved_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(files) DO UPDATE SET minutes=excluded.minutes, "
                "note=excluded.note, saved_at=excluded.saved_at",
                (files, minutes, note, job_store.timestamp()),
            )
            words = f"{minutes:g} minutes" + (f". {note}" if note else "")
            job_store.record(db, identity, "Disc runtime set", words, key)
        return done(identity, "runtime")

    @app.post("/item/{identity}/match")
    def save_match(identity: str, fields=Depends(web.signed_form)):
        _job, saved, row = lookup(identity)
        key = str(saved.get("rating_key", ""))
        if not key:
            raise HTTPException(status_code=400, detail="This file is not in Plex")
        if fields.get("clear") == "1":
            with job_store.connect() as db:
                db.execute("DELETE FROM matches WHERE rating_key=?", (key,))
                job_store.record(db, identity, "TMDB match removed", "", key)
            return done(identity, "match-cleared")
        try:
            movie_id = parse_tmdb(fields.get("movie"))
            engine.reload_config()
            movie = engine.tmdb_movie(movie_id, force=True)
        except connections.RemoteError as error:
            message = "TMDB has no movie with that ID." if error.code == 404 else f"{error}."
            return detail(row, error=message, status=422)
        except (ValueError, OSError) as error:
            return detail(row, error=str(error), status=422)
        with job_store.connect() as db:
            db.execute(
                "INSERT INTO matches(rating_key, movie_id, saved_at) VALUES (?, ?, ?) "
                "ON CONFLICT(rating_key) DO UPDATE SET movie_id=excluded.movie_id, "
                "saved_at=excluded.saved_at",
                (key, movie["movie_id"], job_store.timestamp()),
            )
            words = f"{movie['title']} ({movie['year']}), TMDB {movie['movie_id']}"
            job_store.record(db, identity, "TMDB match set", words, key)
        return done(identity, "match")

    @app.post("/item/{identity}/recheck")
    def recheck(identity: str, _fields=Depends(web.signed_form)):
        job, saved, row = lookup(identity)
        try:
            fresh = worker.recheck(job["id"], saved)
        except (RuntimeError, worker.ScanError, connections.RemoteError) as error:
            return detail(row, error=str(error), status=409)
        except (ValueError, OSError):
            message = "The file could not be measured. Check the connection settings."
            return detail(row, error=message, status=409)
        return done(validations.identity(fresh), "checked")
