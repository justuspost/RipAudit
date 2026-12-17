import csv
import io
import json
import math
import sqlite3
from collections import Counter
from html import escape
from urllib.parse import urlencode

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

import paths
import validations

GAPS = {"SHORT_REVIEW", "LONG_OR_DIFFERENT_CUT"}
NOT_FOUND = {"NO_EXPECTED_RUNTIME"}
PASS = {"NO_RUNTIME_ISSUE"}

EXPLANATIONS = {
    "SHORT_REVIEW": (
        "The measured file is shorter than the TMDB runtime by more than "
        "5 minutes or 5 percent, whichever is larger. Check the rip. "
        "This is not proof the rip is incomplete."
    ),
    "LONG_OR_DIFFERENT_CUT": (
        "The measured file is longer than the TMDB runtime by more than "
        "5 minutes or 5 percent. This is often a different cut or the "
        "wrong expected runtime, not the same problem as a short rip."
    ),
    "PROBE_WARNING_REVIEW": (
        "FFprobe returned a duration and also wrote to its error output. "
        "The measured runtime was still within 5 minutes or 5 percent of "
        "the TMDB runtime, so this is not classified as too short or too "
        "long. The exact FFprobe message was not saved."
    ),
    "NO_RUNTIME_ISSUE": (
        "The measured runtime is within 5 minutes or 5 percent of the TMDB "
        "runtime, whichever is larger. This is not proof the rip is complete."
    ),
    "NO_EXPECTED_RUNTIME": (
        "No expected runtime is available from TMDB. The movie may be "
        "unmatched or the provider has no runtime. The file is not missing "
        "from the archive."
    ),
    "FILE_CHECK_ERROR": (
        "The file could not be measured. It may be missing, still changing, "
        "outside the media folder, or unreadable by FFprobe."
    ),
    "TMDB_LOOKUP_ERROR": (
        "TMDB could not be reached or did not return a usable runtime for "
        "this title."
    ),
    "PLEX_ERROR": "Plex did not return metadata for this movie.",
    "NO_MEDIA": "Plex returned the movie but no media file.",
    "DATA_ERROR": "The saved result could not be read.",
}


def result_mark(status, note=""):
    label = LABELS.get(status, status or "Unknown")
    explanation = EXPLANATIONS.get(
        status,
        "This result does not match a known review category.",
    )
    detail = str(note or "").strip()
    extra = f"<p>{text(detail)}</p>" if detail else ""
    return (
        f'<span class="result" tabindex="0">'
        f'<span class="pill {pill_class(status)}">{text(label)}</span>'
        f'<span class="popup" role="tooltip">{text(explanation)}{extra}</span>'
        "</span>"
    )


def pill_class(status):
    if status == "SHORT_REVIEW":
        return "short"
    if status in {
        "FILE_CHECK_ERROR",
        "PROBE_WARNING_REVIEW",
        "PLEX_ERROR",
        "TMDB_LOOKUP_ERROR",
        "DATA_ERROR",
    }:
        return "bad"
    return ""


LABELS = {
    "NO_RUNTIME_ISSUE": "No runtime issue",
    "SHORT_REVIEW": "Too short",
    "LONG_OR_DIFFERENT_CUT": "Too long",
    "PROBE_WARNING_REVIEW": "Probe warning",
    "NO_EXPECTED_RUNTIME": "Expected runtime unavailable",
    "FILE_CHECK_ERROR": "File-check error",
    "TMDB_LOOKUP_ERROR": "TMDB lookup error",
    "PLEX_ERROR": "Plex metadata error",
    "NO_MEDIA": "No media",
    "DATA_ERROR": "Unreadable saved result",
}


def text(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return escape(str(value), quote=True)


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def minutes(value):
    value = number(value)
    return "—" if value is None else f"{value:.2f}"


def clock(value):
    total = number(value)
    if total is None:
        return "—"
    sign = "−" if total < 0 else ""
    whole = int(round(abs(total)))
    hours, mins = divmod(whole, 60)
    return f"{sign}{hours}:{mins:02d}"


def minute_words(value):
    total = number(value)
    if total is None:
        return ""
    shown = int(round(abs(total)))
    unit = "minute" if shown == 1 else "minutes"
    return f"{shown} {unit}"


def duration_cell(value, label):
    words = minute_words(value)
    detail = f'<small>{words}</small>' if words else ""
    return (
        f'<td class="num duration" data-label="{label}">'
        f'<span class="clock">{clock(value)}</span>{detail}</td>'
    )


def category(row):
    status = row.get("status", "")
    if status in GAPS:
        return "gaps"
    if status in NOT_FOUND:
        return "not-found"
    if status in PASS:
        return "pass"
    return "errors"


def load_inventory():
    db = sqlite3.connect(
        f"file:{paths.state_file()}?mode=ro", uri=True
    )
    db.row_factory = sqlite3.Row
    try:
        job = db.execute(
            "SELECT id, finished_at FROM jobs "
            "WHERE status='completed' AND movie_limit=0 "
            "ORDER BY finished_at DESC, created_at DESC LIMIT 1"
        ).fetchone()
        if job is None:
            return None, []
        rows = []
        for record in db.execute(
            "SELECT payload FROM results WHERE job_id=? ORDER BY id",
            (job["id"],),
        ):
            try:
                payload = json.loads(record["payload"])
                if not isinstance(payload, dict):
                    raise ValueError()
            except (ValueError, TypeError):
                payload = {
                    "title": "Unreadable saved result",
                    "status": "DATA_ERROR",
                    "note": "The stored result could not be decoded.",
                }
            rows.append(payload)
        return dict(job), rows
    finally:
        db.close()


def review_sort_key(row):
    status = row.get("status")
    short_first = 0 if status == "SHORT_REVIEW" else 1
    delta = number(row.get("short_by_minutes"))
    magnitude = -(abs(delta) if delta is not None else 0)
    return (
        short_first,
        magnitude,
        str(row.get("title", "")).casefold(),
        str(row.get("version", "")),
    )


def selected_rows(rows, section, validated, show_validated):
    chosen = []
    for row in rows:
        if section != "inventory" and category(row) != section:
            continue
        if (
            section == "gaps"
            and not show_validated
            and validations.identity(row) in validated
        ):
            continue
        chosen.append(row)
    return chosen


def safe_next(value):
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or "\n" in value
        or "\r" in value
    ):
        return "/"
    return value


def install(app, require_login, render, parse_fields, csrf_token):
    def find_row(identity):
        _job, rows = load_inventory()
        for row in rows:
            if validations.identity(row) == identity:
                return row
        return None

    @app.post("/validations", dependencies=[Depends(require_login)])
    async def save_validation(request: Request):
        from fastapi.responses import RedirectResponse

        fields = await parse_fields(request)
        identity = fields.get("identity", [""])[0]
        if not identity or len(fields.get("identity", [])) != 1:
            raise HTTPException(status_code=400, detail="Invalid validation")
        try:
            row = find_row(identity)
        except (sqlite3.Error, OSError):
            raise HTTPException(status_code=500, detail="Results unavailable")
        if row is None:
            raise HTTPException(status_code=404, detail="Result not in the latest full scan")
        checked = fields.get("validated", ["0"])[-1] == "1"
        if checked:
            validations.set_validated(row)
        else:
            validations.clear_validated(row)
        target = safe_next(fields.get("next", ["/"])[0])
        joiner = "&" if "?" in target else "?"
        return RedirectResponse(
            target + joiner + "validated=1", status_code=303
        )

    def view(request, section):
        titles = {
            "gaps": "Gaps",
            "inventory": "Full inventory",
            "not-found": "Not found",
            "errors": "Errors & warnings",
        }
        try:
            job, rows = load_inventory()
            validated = validations.validated_ids()
        except (sqlite3.Error, OSError):
            return render(
                "<h1>Inventory unavailable</h1>"
                "<p>The saved scan results could not be read.</p>"
                '<p><a href="/jobs">Open scans</a></p>'
            )

        if job is None:
            return render(
                f"<h1>{titles[section]}</h1>"
                "<p>No completed full-library scan is available.</p>"
                '<p><a href="/jobs">Start a full scan</a></p>'
            )

        counts = Counter(category(row) for row in rows)
        validated_gaps = sum(
            1
            for row in rows
            if category(row) == "gaps" and validations.identity(row) in validated
        )
        open_short = sum(
            1
            for row in rows
            if row.get("status") == "SHORT_REVIEW"
            and validations.identity(row) not in validated
        )
        open_long = sum(
            1
            for row in rows
            if row.get("status") == "LONG_OR_DIFFERENT_CUT"
            and validations.identity(row) not in validated
        )
        show_validated = request.query_params.get("show_validated") == "1"
        cards = (
            ("/", "Too short", open_short, section == "gaps" and not show_validated),
            ("/inventory", "Inventory", len(rows), section == "inventory"),
            ("/not-found", "Not found", counts["not-found"], section == "not-found"),
            ("/errors", "Errors", counts["errors"], section == "errors"),
        )
        summary = '<div class="counts">'
        for href, label, count, selected in cards:
            summary += (
                f'<a class="count{" selected" if selected else ""}" href="{href}">'
                f"<small>{label}</small><span class=\"num\">{count}</span></a>"
            )
        summary += "</div>"
        descriptions = {
            "gaps": (
                "Too short is listed first. A file that is clearly short "
                "needs the rip checked. Too long is a different issue, often "
                "a different cut or the wrong expected runtime, and it can "
                "still be marked good."
            ),
            "inventory": "All saved result rows from the selected full scan.",
            "not-found": (
                "No expected runtime is available. This may indicate "
                "missing metadata or an unresolved match; it does not "
                "mean a file is missing from your archive."
            ),
            "errors": (
                "Probe warnings, file-check failures, and other "
                "unclassified statuses. These are separate from "
                "measured runtime gaps."
            ),
        }
        query = request.query_params.get("q", "").strip()
        selected = selected_rows(rows, section, validated, show_validated)
        if query:
            needle = query.casefold()
            selected = [
                row
                for row in selected
                if needle
                in " ".join(
                    str(row.get(key, ""))
                    for key in ("title", "year", "edition", "status")
                ).casefold()
            ]
        if section == "gaps":
            selected.sort(key=review_sort_key)
        else:
            selected.sort(
                key=lambda row: (
                    str(row.get("title", "")).casefold(),
                    str(row.get("year", "")),
                    str(row.get("version", "")),
                )
            )
        size = 50
        pages = max(1, (len(selected) + size - 1) // size)
        try:
            current_page = int(request.query_params.get("page", "1"))
        except ValueError:
            current_page = 1
        current_page = max(1, min(current_page, pages))
        start = (current_page - 1) * size
        notice = (
            '<div class="banner" role="status">Validation saved. '
            "Open gaps hide it until the file changes or you clear the check.</div>"
            if request.query_params.get("validated") == "1"
            else ""
        )
        if section == "gaps" and show_validated:
            toggle = f'<a href="/">Hide {validated_gaps} validated</a>'
        elif section == "gaps":
            toggle = f'<a href="/?show_validated=1">Show {validated_gaps} validated</a>'
        else:
            toggle = ""
        content = (
            f"<h1>{titles[section]}</h1>"
            f'<p class="finding">{descriptions[section]}</p>'
            f"{notice}{summary}"
            '<div class="toolbar"><form method="get">'
            + (
                '<input type="hidden" name="show_validated" value="1">'
                if show_validated
                else ""
            )
            + f'<input name="q" value="{text(query)}" '
            'placeholder="Search title, year or edition" aria-label="Search"> '
            '<button class="secondary" type="submit">Search</button>'
            "</form>"
            f'<p class="meta">{len(selected)} rows'
            f"{(' · ' + toggle) if toggle else ''}"
            f' · <a href="/jobs/{text(job["id"])}">Full scan {text(str(job["finished_at"])[:16].replace("T", " "))}</a>'
            ' · <a href="/inventory.csv">CSV</a></p></div>'
        )
        if not selected:
            content += '<p class="empty">No titles in this view.</p>'
        else:
            content += (
                '<div class="table-wrap"><table><thead><tr>'
                "<th>Title</th><th>Result</th>"
                '<th class="num">Measured</th><th class="num">Expected</th>'
                '<th class="num">Difference, minutes</th><th>Good to go</th>'
                "</tr></thead><tbody>"
            )
            last_group = None
            for row in selected[start : start + size]:
                actual = number(row.get("actual_minutes"))
                expected = number(row.get("expected_minutes"))
                difference = (
                    "—"
                    if actual is None or expected is None
                    else f"{actual - expected:+.2f}"
                )
                status = str(row.get("status", "UNKNOWN"))
                files = row.get("files", [])
                if isinstance(files, list):
                    files = "\n".join(
                        item if isinstance(item, str) else json.dumps(item)
                        for item in files
                    )
                fill = 0
                bar_class = "runtime"
                if actual is not None and expected not in (None, 0):
                    fill = max(0, min(100, round(actual / expected * 100)))
                    if status == "SHORT_REVIEW":
                        bar_class = "runtime short"
                    elif status == "LONG_OR_DIFFERENT_CUT":
                        bar_class = "runtime long"
                        fill = 100
                diff_class = "num diff short" if status == "SHORT_REVIEW" else "num"
                edition = text(row.get("edition", ""))
                version = text(row.get("version", ""))
                measured_clock = clock(row.get("actual_minutes"))
                expected_clock = clock(row.get("expected_minutes"))
                runtime_label = (
                    f"{measured_clock} of {expected_clock}"
                    if measured_clock != "—" and expected_clock != "—"
                    else ""
                )
                sub = " · ".join(
                    part for part in (
                        text(row.get("year", "")),
                        edition,
                        f"Version {version}" if version else "",
                        runtime_label,
                    ) if part
                )
                evidence = (
                    "<details><summary>File</summary>"
                    f"<p>{text(row.get('note', ''))}</p>"
                    f'<pre>{text(files)}</pre>'
                    "</details>"
                )
                row_identity = validations.identity(row)
                checked = "checked" if row_identity in validated else ""
                next_url = request.url.path
                if request.url.query:
                    next_url += "?" + request.url.query
                if section == "gaps" and status in ("SHORT_REVIEW", "LONG_OR_DIFFERENT_CUT") and status != last_group:
                    last_group = status
                    heading = "Too short" if status == "SHORT_REVIEW" else "Too long"
                    note = (
                        "These measured files are short enough to re-check the rip."
                        if status == "SHORT_REVIEW"
                        else "Longer than the lookup. Often a different cut or the wrong expected runtime. These can still be marked good."
                    )
                    content += (
                        '<tr class="group"><td colspan="6">'
                        f"<h2>{heading}</h2><p>{note}</p></td></tr>"
                    )
                if difference == "—":
                    difference_cell = (
                        f'<td class="{diff_class}" data-label="Difference, minutes">—</td>'
                    )
                else:
                    signed = (
                        clock(actual - expected)
                        if actual is not None and expected is not None
                        else "—"
                    )
                    difference_cell = (
                        f'<td class="{diff_class} duration" data-label="Difference, minutes">'
                        f'<span class="clock">{signed}</span>'
                        f"<small>{difference} minutes</small></td>"
                    )
                content += (
                    "<tr>"
                    f'<td class="title-cell"><strong>{text(row.get("title", ""))}</strong>'
                    f'<span class="sub">{sub}</span>'
                    f'<span class="{bar_class}" style="--fill:{fill}%"><i></i></span>'
                    f"{evidence}</td>"
                    f'<td>{result_mark(status, row.get("note", ""))}</td>'
                    + duration_cell(row.get("actual_minutes"), "Measured")
                    + duration_cell(row.get("expected_minutes"), "Expected")
                    + difference_cell
                    + '<td><form class="row-action" method="post" action="/validations">'
                    f'<input type="hidden" name="token" value="{text(csrf_token)}">'
                    f'<input type="hidden" name="identity" value="{text(row_identity)}">'
                    f'<input type="hidden" name="next" value="{text(next_url)}">'
                    '<input type="hidden" name="validated" value="0">'
                    f'<label class="check"><input type="checkbox" name="validated" value="1" {checked} '
                    'onchange="this.form.submit()" aria-label="Validated — good to go"> Good to go</label>'
                    '<button class="quiet" type="submit">Save</button>'
                    "</form></td></tr>"
                )
            content += "</tbody></table></div>"

        def link(page_number, label):
            params = {"q": query, "page": page_number}
            if show_validated:
                params["show_validated"] = "1"
            return (
                f'<a href="{text(request.url.path)}?{text(urlencode(params))}">'
                f"{label}</a>"
            )

        content += f'<p class="pager"><span>{start + 1 if selected else 0}–{min(start + size, len(selected))} of {len(selected)}</span>'
        if current_page > 1:
            content += link(current_page - 1, "Previous")
        if current_page < pages:
            content += link(current_page + 1, "Next")
        content += "</p>"
        return render(content)

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_login)])
    def gaps_page(request: Request):
        return view(request, "gaps")

    @app.get(
        "/inventory",
        response_class=HTMLResponse,
        dependencies=[Depends(require_login)],
    )
    def inventory_page(request: Request):
        return view(request, "inventory")

    @app.get(
        "/not-found",
        response_class=HTMLResponse,
        dependencies=[Depends(require_login)],
    )
    def not_found_page(request: Request):
        return view(request, "not-found")

    @app.get(
        "/errors",
        response_class=HTMLResponse,
        dependencies=[Depends(require_login)],
    )
    def errors_page(request: Request):
        return view(request, "errors")

    @app.get("/inventory.csv", dependencies=[Depends(require_login)])
    def inventory_csv():
        try:
            _job, rows = load_inventory()
            validated = validations.validated_ids()
        except (sqlite3.Error, OSError):
            raise HTTPException(status_code=500, detail="Results unavailable")
        if not rows:
            raise HTTPException(status_code=404, detail="No full scan")
        buffer = io.StringIO()
        fields = [
            "title",
            "year",
            "edition",
            "version",
            "status",
            "actual_minutes",
            "expected_minutes",
            "short_by_minutes",
            "validated",
            "tmdb_id",
            "files",
            "note",
        ]
        writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            exported = dict(row)
            exported["validated"] = (
                "yes" if validations.identity(row) in validated else "no"
            )
            writer.writerow(exported)
        return Response(
            buffer.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="ripaudit-inventory.csv"',
                "Cache-Control": "no-store",
            },
        )
