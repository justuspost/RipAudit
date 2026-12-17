import csv
import json
import re
import secrets
from contextlib import asynccontextmanager
from contextvars import ContextVar
from html import escape
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

import audit_views
import auth_store
import job_store
import schedule
import settings_store
import settings_ui
import worker
from version import VERSION

security = HTTPBasic(auto_error=False)
action_token = secrets.token_urlsafe(32)
current_path = ContextVar("current_path", default="/")
MARK = (
    '<svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">'
    '<rect x="3" y="5" width="18" height="14" rx="1.5" fill="none" '
    'stroke="currentColor" stroke-width="1.5"/>'
    '<rect x="6" y="8" width="7" height="8" fill="currentColor"/>'
    "</svg>"
)


@asynccontextmanager
async def lifespan(_app):
    job_store.initialize()
    try:
        auth_store.ensure_setup_token()
    except OSError:
        pass
    schedule.start()
    yield
    schedule.stop_timer()


app = FastAPI(
    title="RipAudit",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


@app.middleware("http")
async def remember_path(request: Request, call_next):
    token = current_path.set(request.url.path)
    try:
        return await call_next(request)
    finally:
        current_path.reset(token)


@app.get("/static/app.css")
def stylesheet():
    return FileResponse(
        Path(__file__).parent / "static" / "app.css",
        media_type="text/css",
        headers={"Cache-Control": "no-store"},
    )

@app.get("/static/tooltips.js")
def tooltip_script():
    return FileResponse(
        Path(__file__).parent / "static" / "tooltips.js",
        media_type="text/javascript",
        headers={"Cache-Control": "no-store"},
    )


def nav_link(href, label, count=None):
    path = current_path.get()
    current = path == href or (href != "/" and path.startswith(href))
    if href == "/" and path != "/":
        current = False
    attribute = ' aria-current="page"' if current else ""
    chip = (
        f'<span class="count-chip">{count}</span>'
        if count is not None
        else ""
    )
    return f'<a href="{href}"{attribute}>{label}{chip}</a>'


def open_gap_count():
    try:
        import audit_views
        import validations

        _job, rows = audit_views.load_inventory()
        if not rows:
            return None
        validated = validations.validated_ids()
        return sum(
            1
            for row in rows
            if row.get("status") == "SHORT_REVIEW"
            and validations.identity(row) not in validated
        )
    except Exception:
        return None


def page(content, navigation=True):
    head = (
        "<!doctype html><html lang=\"en\"><head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>RipAudit</title>"
        '<link rel="preconnect" href="https://fonts.googleapis.com">'
        '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
        '<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&display=swap" rel="stylesheet">'
        '<link rel="stylesheet" href="/static/app.css">'
        "</head><body>"
    )
    if not navigation:
        return HTMLResponse(
            head + '<div class="setup-wrap">' + content + "</div></body></html>",
            headers={"Cache-Control": "no-store"},
        )
    gaps = open_gap_count()
    gap_chip = gaps if gaps is not None else None
    scope = (
        f"{gaps} versions are too short"
        if gaps
        else "No open runtime gaps"
        if gaps == 0
        else "Plex movie library"
    )
    sidebar = (
        "<aside class=\"sidebar\">"
        f'<a class="brand" href="/">{MARK}RipAudit</a>'
        '<div class="nav-group"><p class="nav-label">Review</p><nav aria-label="Review">'
        + nav_link("/", "Gaps", gap_chip)
        + nav_link("/inventory", "Inventory")
        + nav_link("/not-found", "Not found")
        + nav_link("/errors", "Errors")
        + "</nav></div>"
        '<div class="nav-group"><p class="nav-label">Library</p><nav aria-label="Library">'
        + nav_link("/jobs", "Scans")
        + nav_link("/reports", "Reports")
        + nav_link("/settings", "Settings")
        + "</nav></div>"
        f"<footer>RipAudit {escape(VERSION)}. A runtime flag is not proof of an incomplete rip.</footer>"
        "</aside>"
    )
    body = (
        '<div class="shell">'
        '<input id="nav-toggle" class="nav-toggle" type="checkbox">'
        + sidebar
        + '<div class="workspace"><header class="top">'
        '<label class="menu-button" for="nav-toggle">Menu</label>'
        f'<p class="scope">{escape(scope)}</p>'
        '<a class="secondary" href="/jobs">Scans</a>'
        "</header><main>"
        + content
        + "</main></div></div>"
        + '<script src="/static/tooltips.js"></script></body></html>'
    )
    return HTMLResponse(head + body, headers={"Cache-Control": "no-store"})


def cell(value):
    return "<td>" + escape(str(value if value is not None else "")) + "</td>"


class SetupRequired(Exception):
    pass


@app.exception_handler(SetupRequired)
async def redirect_to_setup(_request, _exc):
    try:
        auth_store.ensure_setup_token()
    except OSError:
        pass
    return RedirectResponse("/setup", status_code=303)


def require_login(credentials: HTTPBasicCredentials = Depends(security)):
    if not auth_store.ready():
        raise SetupRequired()
    if credentials is None or not auth_store.verify(
        credentials.username, credentials.password
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid login",
            headers={"WWW-Authenticate": 'Basic realm="RipAudit"'},
        )


async def action_fields(request):
    body = await request.body()
    if len(body) > 16384:
        raise HTTPException(status_code=413)
    fields = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    token = fields.get("token", [""])[0]
    if not secrets.compare_digest(token, action_token):
        raise HTTPException(status_code=403, detail="Reload the page")
    return fields


@app.get("/health")
def health():
    return {"status": "ok", "version": VERSION}


@app.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    if auth_store.ready():
        raise HTTPException(status_code=404)
    notice = ""
    if request.query_params.get("error") == "1":
        notice = (
            '<div class="banner bad" role="alert">Setup was not saved. '
            "Check the setup token, password, Plex URL, library IDs, and tokens.</div>"
        )
    return page(
        f"""
        <div class="setup">
        <h1>Set up RipAudit</h1>
        {notice}
        <p class="finding">Read the one-time setup token from the server file. It is not shown here.</p>
        <form method="post" action="/setup" autocomplete="off">
          <label>Setup token
            <input name="setup_token" type="password" required>
          </label>
          <label>Admin password
            <input name="password" type="password" required>
          </label>
          <label>Confirm password
            <input name="confirm_password" type="password" required>
          </label>
          <label>Plex URL
            <input name="plex_url" type="url" required placeholder="http://plex-host:32400">
          </label>
          <label>Movie library IDs
            <input name="library_ids" required value="1">
          </label>
          <label>Plex token
            <input name="plex_token" type="password" required>
          </label>
          <label>TMDB API Read Access Token
            <input name="tmdb_token" type="password" required>
          </label>
          <button class="primary" type="submit">Create account and save settings</button>
        </form>
        </div>
        """,
        navigation=False,
    )


@app.post("/setup")
async def setup_submit(request: Request):
    if auth_store.ready():
        raise HTTPException(status_code=404)
    body = await request.body()
    if len(body) > 16384:
        raise HTTPException(status_code=413)
    fields = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)

    def field(name):
        values = fields.get(name, [""])
        if len(values) != 1:
            raise ValueError("duplicate")
        return values[0].strip()

    try:
        if not auth_store.setup_token_matches(field("setup_token")):
            raise ValueError("token")
        password = field("password")
        if password != field("confirm_password"):
            raise ValueError("password")
        libraries = [
            value.strip()
            for value in field("library_ids").split(",")
            if value.strip()
        ]
        settings_store.save(
            {
                "plex_url": field("plex_url"),
                "plex_token": field("plex_token"),
                "tmdb_token": field("tmdb_token"),
                "library_ids": libraries,
            }
        )
        auth_store.save_password(password)
        auth_store.clear_setup_token()
    except Exception:
        return RedirectResponse("/setup?error=1", status_code=303)
    return page(
        "<h1>Setup complete</h1>"
        "<p>Sign in as admin with the password you just set.</p>"
        '<p><a href="/">Open RipAudit</a></p>',
        navigation=False,
    )


@app.get("/reports", dependencies=[Depends(require_login)])
def reports_page():
    import paths

    root = paths.reports_dir()
    reports = sorted(root.glob("audit-*.csv"), reverse=True) if root.is_dir() else []
    heading = "<h1>Reports</h1><p class=\"finding\">CSV files saved by earlier scans.</p>"
    if not reports:
        return page(heading + '<p class="empty">No saved CSV reports are in /reports.</p>')
    latest = reports[0]
    with latest.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    issues = [row for row in rows if row.get("status") != "NO_RUNTIME_ISSUE"]
    content = heading + f"<p>{escape(latest.name)} — {len(rows)} rows, {len(issues)} not marked as no runtime issue.</p>"
    content += f'<p><a href="/reports/{escape(latest.name)}">Download {escape(latest.name)}</a></p>'
    content += "<ul>"
    for report in reports[:20]:
        content += f'<li><a href="/reports/{escape(report.name)}">{escape(report.name)}</a></li>'
    content += "</ul>"
    return page(content)


@app.get("/reports/{name}", dependencies=[Depends(require_login)])
def download_report(name: str):
    import paths

    if not re.fullmatch(r"(audit|exceptions)-\d{8}-\d{6}\.csv", name):
        raise HTTPException(status_code=404)
    root = paths.reports_dir().resolve()
    target = (root / name).resolve()
    if target.parent != root or not target.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(
        target,
        media_type="text/csv",
        filename=name,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/jobs/start", dependencies=[Depends(require_login)])
async def start_scan(request: Request):
    fields = await action_fields(request)
    if not settings_store.ready():
        raise HTTPException(status_code=400, detail="Save Plex and TMDB settings first")
    try:
        limit = int(fields.get("limit", ["0"])[0])
        job_id = worker.start_job(limit)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid scan choice")
    except RuntimeError:
        raise HTTPException(status_code=409, detail="A scan is active")
    return RedirectResponse("/jobs/" + job_id, status_code=303)


@app.post("/jobs/{job_id}/cancel", dependencies=[Depends(require_login)])
async def cancel_scan(job_id: str, request: Request):
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(status_code=404)
    await action_fields(request)
    worker.cancel_job(job_id)
    return RedirectResponse("/jobs/" + job_id, status_code=303)


@app.post("/jobs/schedule", dependencies=[Depends(require_login)])
async def save_schedule(request: Request):
    fields = await action_fields(request)
    raw = fields.get("interval_hours", [""])[0]
    try:
        schedule.save(schedule.parse_hours(raw))
    except ValueError:
        return RedirectResponse("/jobs?timer=invalid", status_code=303)
    return RedirectResponse("/jobs?timer=saved", status_code=303)


def scan_form(limit, label, primary=False):
    kind = "primary" if primary else "secondary"
    return (
        '<form method="post" action="/jobs/start">'
        f'<input type="hidden" name="token" value="{action_token}">'
        f'<input type="hidden" name="limit" value="{limit}">'
        f'<button class="{kind}">{escape(label)}</button></form>'
    )


def timer_panel(notice=""):
    hours = schedule.load()["interval_hours"]
    message = f'<p class="finding">{escape(notice)}</p>' if notice else ""
    return (
        '<section class="setting">'
        "<div><h2>Timer</h2>"
        '<p class="lead">Set the hours between automatic full scans. 0 turns the timer off.</p>'
        "</div>"
        '<form class="panel" method="post" action="/jobs/schedule">'
        f'<input type="hidden" name="token" value="{action_token}">'
        f"{message}"
        "<label>Hours between full scans"
        f'<input name="interval_hours" type="number" min="0" max="8760" step="1" required value="{hours}">'
        "</label>"
        '<p class="hint">A scan already running is left alone. If the last full scan is already older than this interval, the next one starts within a minute.</p>'
        f'<p class="status-line">{escape(schedule.status_text())}</p>'
        '<button class="primary" type="submit">Save timer</button>'
        "</form></section>"
    )


@app.get("/jobs", dependencies=[Depends(require_login)])
def jobs_page(request: Request):
    with job_store.connect() as db:
        jobs = db.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT 30"
        ).fetchall()
    notice = {
        "saved": "Timer saved.",
        "invalid": "Enter a whole number of hours from 0 to 8760.",
    }.get(request.query_params.get("timer", ""), "")
    content = '<h1>Scans</h1><p class="finding">One full scan at a time.</p>'
    content += '<div class="actions">'
    content += scan_form(0, "Scan full library", primary=True)
    content += "</div>"
    content += timer_panel(notice)
    content += "<div class='table-wrap'><table>"
    content += "<tr><th>Job</th><th>Status</th><th>Saved results</th><th>Created (UTC)</th></tr>"
    for job in jobs:
        content += (
            f'<tr><td><a href="/jobs/{escape(job["id"])}">{escape(job["id"][:8])}</a></td>'
            + cell(job["status"])
            + cell(job["completed"])
            + cell(job["created_at"])
            + "</tr>"
        )
    return page(content + "</table></div>")


@app.get("/jobs/{job_id}", dependencies=[Depends(require_login)])
def job_detail(job_id: str):
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(status_code=404)
    with job_store.connect() as db:
        job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if job is None:
            raise HTTPException(status_code=404)
        saved = db.execute(
            "SELECT payload FROM results WHERE job_id=? ORDER BY id DESC LIMIT 200",
            (job_id,),
        ).fetchall()
        flagged = db.execute(
            "SELECT COUNT(*) FROM results WHERE job_id=? "
            "AND json_extract(payload,'$.status') != 'NO_RUNTIME_ISSUE'",
            (job_id,),
        ).fetchone()[0]
    active = job["status"] in ("queued", "running", "cancelling")
    content = "<h1>Scan " + escape(job_id[:8]) + "</h1><div class='counts'>"
    for label, value in (
        ("Status", job["status"]),
        ("Saved results", job["completed"]),
        ("Needs review", flagged),
    ):
        content += (
            '<div class="count"><small>'
            + escape(label)
            + '</small><span class="num">'
            + escape(str(value))
            + "</span></div>"
        )
    content += "</div><p class=\"finding\">Current movie: " + escape(job["current_title"] or "—") + "</p>"
    if job["error"]:
        content += "<p>Error: " + escape(job["error"]) + "</p>"
    if active:
        content += (
            f'<form method="post" action="/jobs/{job_id}/cancel">'
            f'<input type="hidden" name="token" value="{action_token}">'
            '<button class="secondary">Request cancellation</button></form>'
            "<script>setTimeout(()=>location.reload(),3000)</script>"
        )
    content += "<div class='table-wrap'><table><tr>"
    for label in ("Movie", "Version", "Actual min", "Expected min", "Result", "Note"):
        content += "<th>" + label + "</th>"
    content += "</tr>"
    for saved_row in saved:
        try:
            row = json.loads(saved_row["payload"])
        except json.JSONDecodeError:
            continue
        content += (
            "<tr>"
            + cell(row.get("title"))
            + cell(row.get("version"))
            + cell(row.get("actual_minutes"))
            + cell(row.get("expected_minutes"))
            + "<td>"
            + audit_views.result_mark(row.get("status"), row.get("note", ""))
            + "</td>"
            + cell(row.get("note"))
            + "</tr>"
        )
    return page(content + "</table></div>")


settings_ui.install(app, require_login, page, action_fields, action_token)
audit_views.install(app, require_login, page, action_fields, action_token)
