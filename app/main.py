import csv
import json
import re
import secrets
from contextlib import asynccontextmanager
from html import escape
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

import audit_views
import auth_store
import job_store
import settings_store
import settings_ui
import worker
from version import VERSION

security = HTTPBasic(auto_error=False)
action_token = secrets.token_urlsafe(32)


@asynccontextmanager
async def lifespan(_app):
    job_store.initialize()
    try:
        auth_store.ensure_setup_token()
    except OSError:
        pass
    yield


app = FastAPI(
    title="RipAudit",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

STYLE = """
<style>
body{background:#10151e;color:#e5eaf2;font:15px system-ui;margin:0;padding:32px}
main{max-width:1450px;margin:auto}
h1{margin-bottom:4px}p,small{color:#aab8ca}
a{color:#77c7ff}nav{display:flex;flex-wrap:wrap;gap:14px;margin:24px 0}
.cards{display:flex;gap:16px;flex-wrap:wrap;margin:24px 0}
.card{background:#1b2533;padding:20px;border-radius:12px;min-width:170px}
.card strong{display:block;font-size:30px}
.table{overflow:auto}table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:13px;border-bottom:1px solid #2b394c;vertical-align:top}
th{color:#aab8ca;white-space:nowrap}
input,button{font:inherit}button{padding:10px 16px;cursor:pointer}
input[type=text],input[type=url],input[type=password],input:not([type]){width:100%;max-width:640px;padding:8px}
label{display:block;margin:12px 0}
label.check{display:flex;gap:8px;align-items:flex-start}
.ok{padding:16px;margin:16px 0;border:2px solid #238636;border-radius:8px;background:#12351f;color:#fff}
.bad{padding:16px;margin:16px 0;border:2px solid #d35;border-radius:8px;background:#3a1520;color:#fff}
pre{white-space:pre-wrap}
footer{margin-top:32px}
</style>
"""


def page(content, navigation=True):
    menu = ""
    if navigation:
        menu = (
            '<nav aria-label="Main navigation">'
            '<a href="/">Home / Gaps</a>'
            '<a href="/inventory">Full inventory</a>'
            '<a href="/not-found">Not found</a>'
            '<a href="/errors">Errors &amp; warnings</a>'
            '<a href="/jobs">Scans</a>'
            '<a href="/settings">Settings</a>'
            '<a href="/reports">Reports</a>'
            "</nav>"
        )
    return HTMLResponse(
        "<!doctype html><html><head>"
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>RipAudit</title>"
        + STYLE
        + "</head><body><main>"
        + menu
        + content
        + f"<footer><small>RipAudit {escape(VERSION)}. "
        "A runtime flag is not proof of an incomplete rip.</small></footer>"
        "</main></body></html>",
        headers={"Cache-Control": "no-store"},
    )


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
            '<div class="bad" role="alert">Setup was not saved. '
            "Check the setup token, password, Plex URL, library IDs, and tokens.</div>"
        )
    return page(
        f"""
        <h1>RipAudit setup</h1>
        {notice}
        <p>Read the one-time setup token from <code>/config/setup-token</code> on the server. It is not shown here.</p>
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
          <button type="submit">Create account and save settings</button>
        </form>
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
    heading = "<h1>Reports</h1><p>Saved CSV files from earlier scans.</p>"
    if not reports:
        return page(heading + "<p>No saved CSV reports are in /reports.</p>")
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
        limit = int(fields.get("limit", ["5"])[0])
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


def scan_form(limit, label):
    return (
        '<form method="post" action="/jobs/start">'
        f'<input type="hidden" name="token" value="{action_token}">'
        f'<input type="hidden" name="limit" value="{limit}">'
        f"<button>{escape(label)}</button></form>"
    )


@app.get("/jobs", dependencies=[Depends(require_login)])
def jobs_page():
    with job_store.connect() as db:
        jobs = db.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT 30"
        ).fetchall()
    content = "<h1>Scans</h1><p>One scan at a time. A five-movie test does not replace the full inventory.</p>"
    content += '<div class="cards">'
    content += scan_form(5, "Test five movies")
    content += scan_form(0, "Scan full library")
    content += "</div><div class='table'><table>"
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
    content = "<h1>Scan " + escape(job_id[:8]) + "</h1><div class='cards'>"
    for label, value in (
        ("Status", job["status"]),
        ("Saved results", job["completed"]),
        ("Needs review", flagged),
    ):
        content += (
            '<div class="card"><strong>'
            + escape(str(value))
            + "</strong>"
            + escape(label)
            + "</div>"
        )
    content += "</div><p>Current movie: " + escape(job["current_title"] or "—") + "</p>"
    if job["error"]:
        content += "<p>Error: " + escape(job["error"]) + "</p>"
    if active:
        content += (
            f'<form method="post" action="/jobs/{job_id}/cancel">'
            f'<input type="hidden" name="token" value="{action_token}">'
            "<button>Request cancellation</button></form>"
            "<script>setTimeout(()=>location.reload(),3000)</script>"
        )
    content += "<div class='table'><table><tr>"
    for label in ("Movie", "Version", "Actual min", "Expected min", "Result", "Note"):
        content += "<th>" + label + "</th>"
    content += "</tr>"
    for saved_row in saved:
        try:
            row = json.loads(saved_row["payload"])
        except json.JSONDecodeError:
            continue
        content += "<tr>" + "".join(
            cell(row.get(key))
            for key in (
                "title",
                "version",
                "actual_minutes",
                "expected_minutes",
                "status",
                "note",
            )
        ) + "</tr>"
    return page(content + "</table></div>")


settings_ui.install(app, require_login, page, action_fields, action_token)
audit_views.install(app, require_login, page, action_fields, action_token)
