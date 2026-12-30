import csv
import io
import json
from collections import Counter
from datetime import datetime
from urllib.parse import urlencode

import inventory
import preferences
import quality
import settings_store
import validations
import web
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from labels import GAPS, GROUPS, LABELS, category, note_words, result_mark
from rules import number
from web import text

PAGE_SIZE = 50
TITLES = {
    "gaps": "Gaps",
    "inventory": "Full inventory",
    "not-found": "Not found",
    "errors": "Errors & warnings",
}
DESCRIPTIONS = {
    "gaps": (
        "Files shorter than the published runtime come first, largest gap at the top. "
        "These are the rips that may be incomplete."
    ),
    "inventory": "Every result from the latest full scan, including the ones that match.",
    "not-found": (
        "There is no expected runtime to compare with, or Plex does not list the file. "
        "It does not mean a file is missing from your archive."
    ),
    "errors": (
        "Files that could not be measured, files still settling, and lookups that "
        "failed. These are separate from runtime gaps."
    ),
}
SORTS = {
    "": "Default order",
    "title": "Title",
    "year": "Newest year",
    "added": "Recently added",
    "short": "Shortest against expected",
    "long": "Longest against expected",
}
FIELDS = (
    "title",
    "year",
    "edition",
    "library",
    "version",
    "status",
    "actual_minutes",
    "expected_minutes",
    "expected_source",
    "short_by_minutes",
    "validated",
    "tmdb_id",
    "quality",
    "bytes",
    "video",
    "audio",
    "subtitles",
    "files",
    "note",
)


def clock(value):
    total = number(value)
    if total is None:
        return "—"
    hours, mins = divmod(int(round(abs(total))), 60)
    return f"{'−' if total < 0 and (hours or mins) else ''}{hours}:{mins:02d}"


def minute_words(value):
    total = number(value)
    if total is None:
        return ""
    shown = int(round(abs(total)))
    return f"{shown} {'minute' if shown == 1 else 'minutes'}"


def duration_cell(value, label):
    words = minute_words(value)
    detail = f"<small>{words}</small>" if words else ""
    return (
        f'<td class="num duration" data-label="{label}">'
        f'<span class="clock">{clock(value)}</span>{detail}</td>'
    )


def difference_cell(row):
    short = number(row.get("short_by_minutes"))
    style = "num diff short" if row["status"] == "SHORT_REVIEW" else "num diff"
    if short is None:
        return f'<td class="{style}" data-label="Difference">—</td>'
    return (
        f'<td class="{style} duration" data-label="Difference">'
        f'<span class="clock">{clock(-short)}</span>'
        f"<small>{-short + 0.0:+.1f} minutes</small></td>"
    )


def title_key(row):
    return (
        str(row.get("title", "")).casefold(),
        str(row.get("year", "")),
        str(row.get("version", "")),
    )


def review_key(row):
    gap = number(row.get("short_by_minutes")) or 0
    return (GAPS.index(row["status"]), -abs(gap), title_key(row))


def added(row):
    return int(number(row.get("added_at")) or 0)


def arrange(rows, section, sort):
    rows = sorted(rows, key=title_key)
    if sort == "year":
        rows.sort(key=lambda row: number(row.get("year")) or 0, reverse=True)
    elif sort == "added":
        rows.sort(key=added, reverse=True)
    elif sort in ("short", "long"):
        sign = -1 if sort == "short" else 1
        known = [row for row in rows if number(row["short_by_minutes"]) is not None]
        known.sort(key=lambda row: sign * row["short_by_minutes"])
        rows = known + [row for row in rows if number(row["short_by_minutes"]) is None]
    elif sort != "title" and section == "gaps":
        rows.sort(key=review_key)
    return rows


class Filters:
    def __init__(self, request):
        get = request.query_params.get
        self.q = get("q", "").strip()[:200]
        self.status = get("status", "")
        self.library = get("library", "")
        self.since = get("since", "")
        self.sort = get("sort", "")
        self.show_validated = "1" if get("show_validated") == "1" else ""
        try:
            self.added_after = datetime.strptime(self.since, "%Y-%m-%d").timestamp()
        except (ValueError, OverflowError):
            self.since, self.added_after = "", 0

    def query(self, **changes):
        names = ("q", "status", "library", "since", "sort", "show_validated")
        values = {**{name: getattr(self, name) for name in names}, **changes}
        return urlencode({key: value for key, value in values.items() if value})

    def keep(self, row):
        if self.status and row["status"] != self.status:
            return False
        if self.library and row.get("library", "") != self.library:
            return False
        if self.added_after and added(row) < self.added_after:
            return False
        searched = ("title", "year", "edition", "files")
        words = " ".join(str(row.get(key, "")) for key in searched)
        return self.q.casefold() in words.casefold()


def select(name, label, options, chosen):
    choices = "".join(
        f'<option value="{text(value)}"{" selected" if value == chosen else ""}>'
        f"{text(shown)}</option>"
        for value, shown in options
    )
    return f'<select name="{name}" aria-label="{label}" data-submit>{choices}</select>'


def toolbar(filters, rows):
    present = {row["status"] for row in rows}
    statuses = [(key, name) for key, name in LABELS.items() if key in present]
    libraries = sorted({row["library"] for row in rows if row.get("library")})
    hidden = (
        '<input type="hidden" name="show_validated" value="1">' if filters.show_validated else ""
    )
    form = (
        f'<form method="get" class="filters">{hidden}'
        f'<input name="q" type="search" value="{text(filters.q)}" '
        'placeholder="Title, year, edition or file" aria-label="Search">'
    )
    if len(statuses) > 1 or filters.status:
        form += select("status", "Result", [("", "All results"), *statuses], filters.status)
    if len(libraries) > 1 or filters.library:
        choices = [("", "All libraries"), *((name, name) for name in libraries)]
        form += select("library", "Library", choices, filters.library)
    form += select("sort", "Sort", SORTS.items(), filters.sort)
    if any(added(row) for row in rows):
        form += (
            '<label class="since">Added since <input name="since" type="date" '
            f'value="{text(filters.since)}" data-submit></label>'
        )
    return form + '<button class="secondary" type="submit">Search</button></form>'


def validate_form(row, target):
    checked = " checked" if row["validated"] else ""
    return (
        '<form class="row-action" method="post" action="/validations">'
        + web.csrf_field()
        + f'<input type="hidden" name="identity" value="{row["identity"]}">'
        f'<input type="hidden" name="next" value="{text(target)}">'
        '<input type="hidden" name="validated" value="0">'
        f'<label class="check"><input type="checkbox" name="validated" value="1"{checked} '
        'data-submit aria-label="Validated — good to go"> Good to go</label>'
        '<noscript><button class="quiet" type="submit">Save</button></noscript></form>'
    )


def runtime_bar(row):
    actual = number(row.get("actual_minutes"))
    expected = number(row.get("expected_minutes"))
    if not actual or not expected:
        return ""
    kinds = {"SHORT_REVIEW": " short", "LONG_OR_DIFFERENT_CUT": " long"}
    fill = max(0, min(100, round(actual / expected * 100)))
    return (
        f'<span class="runtime{kinds.get(row["status"], "")}" style="--fill:{fill}%"><i></i></span>'
    )


def subtitle(row):
    version = str(row.get("version") or "")
    parts = (
        row.get("year"),
        row.get("edition"),
        f"Version {version}" if version not in ("", "1") else "",
        row.get("library"),
        quality.describe(row.get("quality")) or row.get("video"),
    )
    return " · ".join(text(part) for part in parts if part)


def copies(rows):
    """How many versions the movie behind each file has."""
    return {row["identity"]: len(group) for group in quality.group(rows) for row in group}


def table(rows, section, filters, target, limits, versions):
    content = (
        '<div class="table-wrap"><table><thead><tr><th>Title</th><th>Result</th>'
        '<th class="num">Measured</th><th class="num">Expected</th>'
        '<th class="num">Difference</th><th>Good to go</th></tr></thead><tbody>'
    )
    group = None
    for row in rows:
        status = row["status"]
        if section == "gaps" and not filters.sort and status != group:
            group = status
            content += (
                f'<tr class="group"><td colspan="6"><h2>{LABELS[status]}</h2>'
                f"<p>{GROUPS[status]}</p></td></tr>"
            )
        content += (
            f'<tr><td class="title-cell"><a href="/item/{row["identity"]}"><strong>'
            f"{text(row.get('title') or 'Untitled')}</strong></a>"
            f'<span class="sub">{subtitle(row)}</span>'
            + (
                f'<a class="pill versions" href="/duplicates">{versions[row["identity"]]} '
                "versions</a>"
                if row["identity"] in versions
                else ""
            )
            + f"{runtime_bar(row)}</td>"
            f"<td>{result_mark(row, limits)}</td>"
            + duration_cell(row.get("actual_minutes"), "Measured")
            + duration_cell(row.get("expected_minutes"), "Expected")
            + difference_cell(row)
            + f"<td>{validate_form(row, target)}</td></tr>"
        )
    return content + "</tbody></table></div>"


def view(request, section):
    if not settings_store.ready():
        return RedirectResponse("/settings?done=setup", status_code=303)
    job, rows = inventory.load()
    if job is None:
        return web.page(
            f"<h1>{text(TITLES[section])}</h1>"
            '<p class="finding">No full scan has completed yet.</p>'
            '<div class="actions"><a class="button" href="/jobs">Open scans</a></div>',
            gaps=None,
        )
    counts = Counter(category(row["status"]) for row in rows)
    open_short = sum(row["status"] == "SHORT_REVIEW" and not row["validated"] for row in rows)
    members = [row for row in rows if section == "inventory" or category(row["status"]) == section]
    good = sum(row["validated"] for row in members)
    filters = Filters(request)
    if section == "gaps" and not filters.show_validated:
        members = [row for row in members if not row["validated"]]
    selected = arrange([row for row in members if filters.keep(row)], section, filters.sort)

    summary = '<div class="counts">'
    for href, name, label, count in (
        ("/", "gaps", "Too short", open_short),
        ("/inventory", "inventory", "Inventory", len(rows)),
        ("/not-found", "not-found", "Not found", counts["not-found"]),
        ("/errors", "errors", "Errors", counts["errors"]),
    ):
        chosen = " selected" if name == section else ""
        summary += (
            f'<a class="count{chosen}" href="{href}"><small>{label}</small>'
            f'<span class="num">{count}</span></a>'
        )
    summary += "</div>"

    pages = max(1, -(-len(selected) // PAGE_SIZE))
    try:
        current = max(1, min(int(request.query_params.get("page", "1")), pages))
    except ValueError:
        current = 1
    start = (current - 1) * PAGE_SIZE
    shown = selected[start : start + PAGE_SIZE]
    meta = [f"{len(selected)} {'row' if len(selected) == 1 else 'rows'}"]
    if section == "gaps" and good:
        verb, flag = ("Hide", "") if filters.show_validated else ("Show", "1")
        link = f"/?{filters.query(show_validated=flag)}"
        meta.append(f'<a href="{text(link)}">{verb} {good} validated</a>')
    scanned = web.when(job["finished_at"])
    meta.append(f'<a href="/jobs/{text(job["id"])}">Scanned {scanned}</a>')
    export = text(filters.query(section=section))
    meta.append(f'<a href="/inventory.csv?{export}">CSV</a>')
    meta.append(f'<a href="/inventory.json?{export}">JSON</a>')
    here = request.url.path + ("?" + request.url.query if request.url.query else "")
    notice = {
        "1": "Marked good to go. It stays out of Gaps until the file changes.",
        "0": "The good to go check was removed.",
    }.get(request.query_params.get("validated", ""), "")
    content = (
        f'<h1>{text(TITLES[section])}</h1><p class="finding">{DESCRIPTIONS[section]}</p>'
        f"{web.banner(notice)}{summary}"
        f'<div class="toolbar">{toolbar(filters, members)}'
        f'<p class="meta">{" · ".join(meta)}</p></div>'
    )
    if not shown:
        content += '<p class="empty">No titles in this view.</p>'
        return web.page(content, gaps=open_short)
    limits = preferences.load()["thresholds"]
    content += table(shown, section, filters, web.safe_next(here), limits, copies(rows))
    content += f'<p class="pager"><span>{start + 1}–{start + len(shown)} of {len(selected)}</span>'
    for target, label, wanted in (
        (current - 1, "Previous", current > 1),
        (current + 1, "Next", current < pages),
    ):
        if wanted:
            link = f"{request.url.path}?{filters.query(page=target)}"
            content += f'<a href="{text(link)}">{label}</a>'
    return web.page(content + "</p>", gaps=open_short)


def safe_cell(value):
    """Stop a spreadsheet from running a title as a formula."""
    if isinstance(value, list):
        value = ", ".join(map(str, value))
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def exported(request):
    job, rows = inventory.load()
    if job is None:
        raise HTTPException(status_code=404, detail="No full scan")
    section = request.query_params.get("section", "inventory")
    filters = Filters(request)
    if section in TITLES and section != "inventory":
        rows = [row for row in rows if category(row["status"]) == section]
    if section == "gaps" and not filters.show_validated:
        rows = [row for row in rows if not row["validated"]]
    result = []
    for row in arrange([row for row in rows if filters.keep(row)], section, filters.sort):
        item = {key: row.get(key, "") for key in FIELDS}
        item["quality"] = quality.describe(row.get("quality"))
        item["validated"] = "yes" if row["validated"] else "no"
        notes = (row["reason"], row.get("probe_warning"), note_words(row.get("note")))
        item["note"] = " ".join(filter(None, notes))
        result.append(item)
    return job, result


def attachment(body, media_type, name):
    return Response(
        body,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{name}"', **web.NO_STORE},
    )


def install(app):
    @app.get("/")
    def gaps_page(request: Request):
        return view(request, "gaps")

    @app.get("/inventory")
    def inventory_page(request: Request):
        return view(request, "inventory")

    @app.get("/not-found")
    def not_found_page(request: Request):
        return view(request, "not-found")

    @app.get("/errors")
    def errors_page(request: Request):
        return view(request, "errors")

    @app.post("/validations")
    def save_validation(fields=Depends(web.signed_form)):
        _job, saved, _row = inventory.find(fields.get("identity"))
        if saved is None:
            raise HTTPException(status_code=404, detail="Not in the latest full scan")
        good = fields.get("validated", "0") == "1"
        if good:
            validations.set_validated(saved, fields.get("note")[:500])
        else:
            validations.clear_validated(saved)
        target = web.with_flag(web.safe_next(fields.raw("next")), f"validated={int(good)}")
        return RedirectResponse(target, status_code=303)

    @app.get("/inventory.csv")
    def inventory_csv(request: Request):
        _job, rows = exported(request)
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: safe_cell(item) for key, item in row.items()})
        return attachment(buffer.getvalue(), "text/csv", "ripaudit-inventory.csv")

    @app.get("/inventory.json")
    def inventory_json(request: Request):
        job, rows = exported(request)
        body = json.dumps({"scanned_at": job["finished_at"], "results": rows}, indent=2)
        return attachment(body, "application/json", "ripaudit-inventory.json")
