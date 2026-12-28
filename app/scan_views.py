import csv
import re

import audit_views
import inventory
import job_store
import paths
import preferences
import schedule
import settings_store
import web
import worker
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from labels import category, result_mark
from web import text

STATUS = {
    "queued": "Starting",
    "running": "Running",
    "cancelling": "Stopping",
    "cancelled": "Cancelled",
    "completed": "Completed",
    "failed": "Failed",
    "interrupted": "Interrupted by a restart",
}
ACTIVE = ("queued", "running", "cancelling")
NOTICES = {
    "saved": ("Timer saved.", False),
    "invalid": ("Enter a whole number of hours from 0 to 8760.", True),
}
START_ERRORS = {
    "busy": "A scan is already active.",
    "setup": "Save the Plex and TMDB settings first.",
}


def timer_panel(notice, bad):
    hours = schedule.load()["interval_hours"]
    style, role = (" bad", "alert") if bad else ("", "status")
    message = f'<p class="test-result{style}" role="{role}">{notice}</p>' if notice else ""
    return (
        '<section class="setting"><div><h2>Timer</h2><p class="lead">Set the hours between '
        "automatic full scans. 0 turns the timer off.</p></div>"
        f'<form class="panel" method="post" action="/jobs/schedule">{web.csrf_field()}'
        '<label>Hours between full scans<input name="interval_hours" type="number" min="0" '
        f'max="8760" step="1" required value="{hours}"></label>'
        '<p class="hint">Files that have not changed are not measured again, so a repeat '
        "scan is much faster. A scan that fails is tried again within the hour.</p>"
        f'<p class="status-line">{text(schedule.status_text())}</p>'
        '<div class="test-line"><button class="primary" type="submit">Save timer</button>'
        f"{message}</div></form></section>"
    )


def saved_reports():
    root = paths.reports_dir()
    try:
        return sorted(root.glob("audit-*.csv"), reverse=True) if root.is_dir() else []
    except OSError:
        return []


def install(app):
    signed_in = [Depends(web.require_login)]

    @app.get("/jobs", dependencies=signed_in)
    def jobs_page(request: Request):
        with job_store.connect() as db:
            jobs = db.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT 30").fetchall()
        notice, bad = NOTICES.get(request.query_params.get("timer", ""), ("", False))
        problem = START_ERRORS.get(request.query_params.get("error", ""), "")
        running = next((job for job in jobs if job["status"] in ACTIVE), None)
        content = (
            '<h1>Scans</h1><p class="finding">One full scan at a time. Your media is only '
            f"read, never changed.</p>{web.banner(problem, bad=True)}"
            '<div class="actions">'
        )
        if running:
            content += f'<a class="button" href="/jobs/{running["id"]}">Open the running scan</a>'
        else:
            content += (
                f'<form method="post" action="/jobs/start">{web.csrf_field()}'
                '<button class="primary" type="submit">Scan full library</button></form>'
            )
        content += f"</div>{timer_panel(notice, bad)}"
        if not jobs:
            return web.page(content + '<p class="empty">No scans yet.</p>')
        content += (
            '<div class="table-wrap"><table><thead><tr><th>Started</th><th>Status</th>'
            "<th>Saved results</th><th>Finished</th></tr></thead><tbody>"
        )
        for job in jobs:
            reason = f'<span class="sub">{text(job["error"])}</span>' if job["error"] else ""
            content += (
                f'<tr><td><a href="/jobs/{text(job["id"])}">{web.when(job["created_at"])}'
                f"</a></td><td>{text(STATUS.get(job['status'], job['status']))}{reason}</td>"
                f"<td>{job['completed']}</td><td>{web.when(job['finished_at']) or '—'}</td>"
                "</tr>"
            )
        return web.page(content + "</tbody></table></div>")

    @app.post("/jobs/start", dependencies=signed_in)
    def start_scan(_fields=Depends(web.signed_form)):
        if not settings_store.ready():
            return RedirectResponse("/jobs?error=setup", status_code=303)
        try:
            job_id = worker.start_job()
        except RuntimeError:
            return RedirectResponse("/jobs?error=busy", status_code=303)
        return RedirectResponse("/jobs/" + job_id, status_code=303)

    @app.post("/jobs/schedule", dependencies=signed_in)
    def save_schedule(fields=Depends(web.signed_form)):
        try:
            schedule.save(schedule.parse_hours(fields.get("interval_hours")))
        except ValueError:
            return RedirectResponse("/jobs?timer=invalid", status_code=303)
        return RedirectResponse("/jobs?timer=saved", status_code=303)

    @app.post("/jobs/{job_id}/cancel", dependencies=signed_in)
    def cancel_scan(job_id: str, _fields=Depends(web.signed_form)):
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise HTTPException(status_code=404)
        worker.cancel_job(job_id)
        return RedirectResponse("/jobs/" + job_id, status_code=303)

    @app.get("/jobs/{job_id}", dependencies=signed_in)
    def job_detail(job_id: str):
        with job_store.connect() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None:
                raise HTTPException(status_code=404)
            saved = db.execute(
                "SELECT payload FROM results WHERE job_id=? ORDER BY id DESC", (job_id,)
            ).fetchall()
        rows = inventory.evaluate(inventory.decode(item["payload"]) for item in saved)
        gaps = sum(category(row["status"]) == "gaps" for row in rows)
        content = f'<h1>Scan started {web.when(job["created_at"])}</h1><div class="counts">'
        for label, value in (
            ("Status", STATUS.get(job["status"], job["status"])),
            ("Saved results", job["completed"]),
            ("Runtime gaps", gaps),
        ):
            content += (
                f'<div class="count"><small>{label}</small><span class="num">{text(value)}'
                "</span></div>"
            )
        content += "</div>" + web.banner(job["error"], bad=True)
        if job["status"] in ACTIVE:
            content += (
                '<p class="finding" data-refresh="3">Now checking: '
                f"{text(job['current_title']) or '—'}</p>"
                f'<form class="actions" method="post" action="/jobs/{job["id"]}/cancel">'
                f'{web.csrf_field()}<button class="secondary">Stop this scan</button></form>'
            )
        if not rows:
            gone = job["completed"] and job["status"] not in ACTIVE
            message = "Rows from older scans are removed." if gone else "No results yet."
            return web.page(content + f'<p class="empty">{message}</p>')
        content += (
            f'<p class="meta">Latest {min(len(rows), 200)} of {len(rows)} results</p>'
            '<div class="table-wrap"><table><thead><tr><th>Movie</th><th>Result</th>'
            '<th class="num">Measured</th><th class="num">Expected</th></tr></thead><tbody>'
        )
        limits = preferences.load()["thresholds"]
        for row in rows[:200]:
            content += (
                f'<tr><td class="title-cell"><strong>{text(row.get("title"))}</strong>'
                f'<span class="sub">{audit_views.subtitle(row)}</span></td>'
                f"<td>{result_mark(row, limits)}</td>"
                + audit_views.duration_cell(row.get("actual_minutes"), "Measured")
                + audit_views.duration_cell(row.get("expected_minutes"), "Expected")
                + "</tr>"
            )
        return web.page(content + "</tbody></table></div>")

    @app.get("/reports", dependencies=signed_in)
    def reports_page():
        content = (
            '<h1>Reports</h1><p class="finding">Export the current inventory, or open CSV '
            'files saved by earlier scans.</p><div class="actions">'
            '<a class="secondary" href="/inventory.csv">Inventory CSV</a>'
            '<a class="secondary" href="/inventory.json">Inventory JSON</a></div>'
        )
        reports = saved_reports()
        if not reports:
            return web.page(content + '<p class="empty">No saved CSV reports in /reports.</p>')
        try:
            with reports[0].open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            issues = sum(row.get("status") != "NO_RUNTIME_ISSUE" for row in rows)
            content += (
                f"<p>{text(reports[0].name)}: {len(rows)} rows, {issues} not marked as no "
                "runtime issue.</p>"
            )
        except (OSError, ValueError, csv.Error):
            content += web.banner(
                "The latest report cannot be read. Check the permissions of /reports.",
                bad=True,
            )
        links = "".join(
            f'<li><a href="/reports/{text(item.name)}">{text(item.name)}</a></li>'
            for item in reports[:20]
        )
        return web.page(content + f"<ul>{links}</ul>")

    @app.get("/reports/{name}", dependencies=signed_in)
    def download_report(name: str):
        if not re.fullmatch(r"(audit|exceptions)-\d{8}-\d{6}\.csv", name):
            raise HTTPException(status_code=404)
        root = paths.reports_dir().resolve()
        target = (root / name).resolve()
        if target.parent != root:
            raise HTTPException(status_code=404)
        try:
            body = target.read_bytes()
        except OSError:
            raise HTTPException(status_code=404) from None
        return audit_views.attachment(body, "text/csv", name)
