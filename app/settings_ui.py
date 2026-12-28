import json
import os
import subprocess
import sys
from collections import Counter

import auth_store
import connections
import inventory
import job_store
import notify
import paths
import preferences
import schedule
import settings_store
import web
import worker
from audit_views import attachment
from fastapi import Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from version import VERSION
from web import text

DONE = {
    "setup": ("connections", "Account created. Test Plex and TMDB, then start a scan."),
    "connections": ("connections", "Settings saved. The next scan uses them."),
    "limits": ("limits", "Limits saved. Results are updated now, without another scan."),
    "files": ("files", "File settings saved. The next scan uses them."),
    "notify": ("notify", "Notification settings saved."),
    "password": ("password", "Password changed. Other devices were signed out."),
}
LIMITS = (("short", "Slightly short"), ("high", "Too short"), ("long", "Too long"))


def check(name, label, on):
    return (
        f'<input type="hidden" name="{name}" value="0"><label class="check">'
        f'<input type="checkbox" name="{name}" value="1"{" checked" if on else ""}> '
        f"{label}</label>"
    )


def told(message):
    said, bad = message or ("", False)
    if not said:
        return ""
    style, role = (" bad", "alert") if bad else ("", "status")
    return f'<p class="test-result{style}" role="{role}">{text(said)}</p>'


def section(name, title, lead, body, action="", message=None):
    if action:
        body = (
            f'<form class="panel" method="post" action="{action}" autocomplete="off">'
            f"{web.csrf_field()}{body}{told(message)}</form>"
        )
    else:
        body = f'<div class="panel">{body}</div>'
    return (
        f'<section class="setting" id="{name}"><div><h2>{title}</h2>'
        f'<p class="lead">{lead}</p></div>{body}</section>'
    )


def connection_fields():
    try:
        current = settings_store.public_summary()
    except (OSError, ValueError, KeyError):
        current = {"plex_url": "", "library_ids": []}

    def stored(name):
        return "Configured" if current.get(name + "_configured") else "Not configured"

    busy = worker.scan_lock.locked()
    waiting = (
        '<p class="status-line">A scan is running. These can be changed when it finishes.</p>'
        if busy
        else ""
    )
    return f"""{waiting}<fieldset{" disabled" if busy else ""}>
        <label>Plex URL<input name="plex_url" type="url" required
          value="{text(current["plex_url"])}"></label>
        <label>Movie library IDs<input name="library_ids" required
          value="{text(", ".join(current["library_ids"]))}"></label>
        <p class="status-line">Plex token: {stored("plex_token")}</p>
        <label>Replacement Plex token
          <input name="plex_token" type="password" autocomplete="new-password"></label>
        <p class="status-line">TMDB token: {stored("tmdb_token")}</p>
        <label>Replacement TMDB token
          <input name="tmdb_token" type="password" autocomplete="new-password"></label>
        <button class="primary" type="submit">Save settings</button></fieldset>"""


def limit_fields(limits):
    rows = ""
    for name, label in LIMITS:
        rows += f'<fieldset class="pair"><legend>{label}</legend>'
        for unit in ("minutes", "percent"):
            key = f"{name}_{unit}"
            rows += (
                f'<label>{unit.capitalize()}<input name="{key}" type="number" min="0" '
                f'max="600" step="0.1" required value="{limits[key]:g}"></label>'
            )
        rows += "</fieldset>"
    return rows + '<button class="primary" type="submit">Save limits</button>'


def file_fields(prefs):
    mappings = "\n".join(
        f"{item['plex']} => {item['container']}" for item in prefs["path_mappings"]
    )
    unindexed = check(
        "check_unindexed",
        "Also list movie files that Plex has not added",
        prefs["check_unindexed"],
    )
    return f"""<label>Path mappings, one per line
          <textarea name="path_mappings" rows="3" spellcheck="false"
            placeholder="/movies =&gt; /data/movies">{text(mappings)}</textarea></label>
        <label>Minutes to wait after a file changes
          <input name="minimum_age_minutes" type="number" min="0" max="10080" step="1"
            required value="{prefs["minimum_age_minutes"]}"></label>
        {unindexed}
        <label>Names to ignore, one per line
          <textarea name="ignore" rows="4"
            spellcheck="false">{text(chr(10).join(prefs["ignore"]))}</textarea></label>
        <button class="primary" type="submit">Save file settings</button>"""


def notify_fields(chosen):
    kinds = "".join(
        f'<option value="{value}"{" selected" if value == chosen["kind"] else ""}>{label}</option>'
        for value, label in (("none", "Off"), ("ntfy", "ntfy"), ("webhook", "Webhook"))
    )
    clear = check("clear_token", "Remove the stored access token", False)
    return f"""<label>Send to<select name="kind">{kinds}</select></label>
        <label>Topic or webhook URL<input name="url" type="url" value="{text(chosen["url"])}"
          placeholder="https://ntfy.example/ripaudit"></label>
        <p class="status-line">Access token: {"Configured" if chosen["token"] else "None"}</p>
        <label>Replacement access token, optional
          <input name="token_value" type="password" autocomplete="new-password"></label>
        {clear if chosen["token"] else ""}
        {check("digest", "Send one daily summary instead", chosen["digest"])}
        <label>Summary hour, 0 to 23<input name="digest_hour" type="number" min="0" max="23"
          required value="{chosen["digest_hour"]}"></label>
        {check("full_paths", "Include file paths", chosen["full_paths"])}
        <div class="inline-actions">
          <button class="primary" type="submit">Save notifications</button>
          <button class="secondary" type="submit" formaction="/settings/notify-test">Save and
            send a test</button></div>"""


LOGIN_FIELDS = """<label>Current password<input name="current_password" type="password"
          autocomplete="current-password" required></label>
        <label>New password<input name="new_password" type="password"
          autocomplete="new-password" required></label>
        <label>Confirm new password<input name="confirm_password" type="password"
          autocomplete="new-password" required></label>
        <button class="primary" type="submit">Change password</button>"""
ABOUT = """<p class="status-line">The host port is set in the Unraid container settings.
          Updates install the same way as your other containers.</p>
        <p class="status-line"><a href="/diagnostics.json">Download diagnostics</a> for a
          problem report. The file has no tokens, titles or file paths.</p>
        <p class="status-line"><a href="https://www.themoviedb.org" rel="noreferrer noopener"
          target="_blank"><img class="tmdb" src="/static/tmdb-logo.svg" alt="TMDB"></a></p>
        <p class="status-line">This product uses the TMDB API but is not endorsed or
          certified by TMDB.</p>"""


def settings_page(messages=None, status=200):
    messages = messages or {}
    prefs = preferences.load()
    tests = "".join(
        f'<form class="test-line" method="post" action="/settings/test">{web.csrf_field()}'
        f'<input type="hidden" name="provider" value="{provider}">'
        f'<button class="secondary" type="submit">Test {label}</button>'
        f"{told(messages.get(provider))}</form>"
        for provider, label in (("plex", "Plex"), ("tmdb", "TMDB"))
    )
    port = text(os.environ.get("RIPAUDIT_PORT", "8787"))
    sections = (
        (
            "connections",
            "Plex and TMDB",
            "Blank token fields keep the stored credential. Tokens are never sent back to "
            "the browser.",
            connection_fields(),
            "/settings/save",
        ),
        (
            "tests",
            "Connection tests",
            "These use the saved credentials, not unsaved replacements.",
            tests,
            "",
        ),
        (
            "limits",
            "Runtime limits",
            "A file is listed when its difference is over the minutes or the percent, "
            "whichever is smaller for that movie. The percent keeps a large loss in a short "
            "film from being missed.",
            limit_fields(prefs["thresholds"]),
            "/settings/limits",
        ),
        (
            "files",
            "Files",
            f"RipAudit reads media in {text(paths.media_root())}. A path mapping is needed "
            "only if Plex shows a different path for the same file.",
            file_fields(prefs),
            "/settings/files",
        ),
        (
            "notify",
            "Notifications",
            "One message when a scan finds newly short files, and one when scans start to "
            "fail. Files already listed when you turn this on are not sent.",
            notify_fields(prefs["notify"]),
            "/settings/notify",
        ),
        (
            "password",
            "Password",
            f"The username stays admin. Use {auth_store.MINIMUM_LENGTH} characters or more.",
            LOGIN_FIELDS,
            "/settings/password",
        ),
        (
            "about",
            "About",
            f"RipAudit {text(VERSION)}, listening on port {port} inside the container.",
            ABOUT,
            "",
        ),
    )
    content = "".join(section(*item, messages.get(item[0])) for item in sections)
    return web.page(f'<div class="settings"><h1>Settings</h1>{content}</div>', status=status)


def parse_mappings(value):
    result = []
    for line in filter(None, map(str.strip, value.splitlines())):
        plex, arrow, container = line.partition("=>")
        if not arrow:
            raise ValueError("Write each path mapping as: Plex path => RipAudit path.")
        result.append({"plex": plex.strip(), "container": container.strip()})
    return result


def as_number(fields, name, kind=float):
    try:
        return kind(fields.get(name))
    except ValueError:
        raise ValueError("Enter a number in every number field.") from None


def ffprobe_version():
    try:
        output = subprocess.run(
            ["ffprobe", "-version"], capture_output=True, text=True, timeout=10
        ).stdout
        return output.splitlines()[0] if output else ""
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def diagnostics():
    prefs = preferences.load()
    _job, rows = inventory.load()
    failed = [row for row in rows if row["status"] == "FILE_CHECK_ERROR"]
    with job_store.connect() as db:
        jobs = db.execute(
            "SELECT status, created_at, finished_at, completed FROM jobs "
            "ORDER BY created_at DESC LIMIT 10"
        ).fetchall()
        schema = db.execute("PRAGMA user_version").fetchone()[0]
        measured = db.execute("SELECT COUNT(*) FROM probe_cache").fetchone()[0]
    return {
        "version": VERSION,
        "python": sys.version.split()[0],
        "ffprobe": ffprobe_version(),
        "user": f"{os.getuid()}:{os.getgid()}",
        "database_schema": schema,
        "settings_saved": settings_store.ready(),
        "media_readable": os.access(paths.media_root(), os.R_OK | os.X_OK),
        "timer_hours": schedule.load()["interval_hours"],
        "limits": prefs["thresholds"],
        "path_mappings": len(prefs["path_mappings"]),
        "minimum_age_minutes": prefs["minimum_age_minutes"],
        "notifications": prefs["notify"]["kind"],
        "results": Counter(row["status"] for row in rows),
        "file_problems": Counter(str(row.get("note")).split(":")[0] for row in failed),
        "measurements_saved": measured,
        "scans": [dict(row) for row in jobs],
    }


def store_notify(fields):
    prefs = preferences.load()
    previous = prefs["notify"]
    token = fields.get("token_value")
    # A stored token must not follow a change to a different address.
    kept = fields.get("clear_token") != "1" and fields.get("url") == previous["url"]
    if not token and kept:
        token = previous["token"]
    prefs["notify"] = {
        "kind": fields.get("kind"),
        "url": fields.get("url"),
        "token": token,
        "full_paths": fields.get("full_paths") == "1",
        "digest": fields.get("digest") == "1",
        "digest_hour": as_number(fields, "digest_hour", int),
    }
    preferences.save(prefs)
    if previous["kind"] == "none" and prefs["notify"]["kind"] != "none":
        notify.baseline()
    return prefs["notify"]


def install(app):
    signed_in = [Depends(web.require_login)]

    def saved(name):
        return RedirectResponse(f"/settings?done={name}#{name}", status_code=303)

    def refused(name, error):
        if isinstance(error, OSError):
            error = "RipAudit cannot write to /config. Check its permissions."
        return settings_page({name: (str(error), True)}, 422)

    @app.get("/settings", dependencies=signed_in)
    def show_settings(request: Request):
        done = DONE.get(request.query_params.get("done", ""))
        return settings_page({done[0]: (done[1], False)} if done else {})

    @app.get("/diagnostics.json", dependencies=signed_in)
    def download_diagnostics():
        body = json.dumps(diagnostics(), indent=2)
        return attachment(body, "application/json", "ripaudit-diagnostics.json")

    @app.post("/settings/save", dependencies=signed_in)
    def save_settings(fields=Depends(web.signed_form)):
        if not worker.scan_lock.acquire(blocking=False):
            return refused("connections", "A scan is running. Try again when it finishes.")
        try:
            current = {"plex_token": "", "tmdb_token": ""}
            if settings_store.ready():
                current = settings_store.load()
            current["plex_url"] = fields.get("plex_url")
            current["library_ids"] = settings_store.parse_libraries(fields.get("library_ids"))
            for name in ("plex_token", "tmdb_token"):
                current[name] = fields.get(name) or current[name]
            settings_store.save(current)
            problem = None
        except (ValueError, OSError) as error:
            problem = error
        finally:
            worker.scan_lock.release()
        return refused("connections", problem) if problem else saved("connections")

    @app.post("/settings/test", dependencies=signed_in)
    def test_settings(fields=Depends(web.signed_form)):
        provider = fields.get("provider")
        test = {"plex": connections.test_plex, "tmdb": connections.test_tmdb}.get(provider)
        if test is None:
            return settings_page(status=400)
        try:
            result = (test(settings_store.load()), False)
        except (ValueError, OSError):
            result = ("Save the settings first.", True)
        except connections.RemoteError as error:
            result = (f"Test failed. {error}", True)
        return settings_page({provider: result})

    @app.post("/settings/limits", dependencies=signed_in)
    def save_limits(fields=Depends(web.signed_form)):
        prefs = preferences.load()
        try:
            for name in prefs["thresholds"]:
                prefs["thresholds"][name] = as_number(fields, name)
            preferences.save(prefs)
        except (ValueError, OSError) as error:
            return refused("limits", error)
        return saved("limits")

    @app.post("/settings/files", dependencies=signed_in)
    def save_files(fields=Depends(web.signed_form)):
        prefs = preferences.load()
        try:
            prefs["path_mappings"] = parse_mappings(fields.get("path_mappings"))
            prefs["minimum_age_minutes"] = as_number(fields, "minimum_age_minutes", int)
            prefs["check_unindexed"] = fields.get("check_unindexed") == "1"
            names = map(str.strip, fields.get("ignore").splitlines())
            prefs["ignore"] = [name for name in names if name]
            preferences.save(prefs)
        except (ValueError, OSError) as error:
            return refused("files", error)
        return saved("files")

    @app.post("/settings/notify", dependencies=signed_in)
    def save_notify(fields=Depends(web.signed_form)):
        try:
            store_notify(fields)
        except (ValueError, OSError) as error:
            return refused("notify", error)
        return saved("notify")

    @app.post("/settings/notify-test", dependencies=signed_in)
    def test_notify(fields=Depends(web.signed_form)):
        try:
            chosen = store_notify(fields)
            if chosen["kind"] == "none":
                raise ValueError("Choose ntfy or Webhook first.")
            notify.deliver(chosen, "RipAudit test", "Notifications are working.")
        except connections.RemoteError as error:
            return refused("notify", f"Saved, but the test failed. {error}")
        except (ValueError, OSError) as error:
            return refused("notify", error)
        return settings_page({"notify": ("Saved, and the test was sent.", False)})

    @app.post("/settings/password", dependencies=signed_in)
    async def change_password(request: Request, fields=Depends(web.signed_form)):
        client = request.client.host if request.client else ""
        new = fields.raw("new_password")
        try:
            if auth_store.blocked(client):
                raise ValueError("Too many attempts. Wait five minutes.")
            current = fields.raw("current_password")
            if not await run_in_threadpool(auth_store.verify, "admin", current):
                auth_store.failed(client)
                raise ValueError("The current password is not correct.")
            if new != fields.raw("confirm_password"):
                raise ValueError("The two new passwords are different.")
            await run_in_threadpool(auth_store.save_password, new)
        except (ValueError, OSError) as error:
            return refused("password", error)
        auth_store.close_all_sessions()
        response = saved("password")
        web.set_session(response, auth_store.open_session())
        return response
