import logging
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

import audit_views
import auth_store
import detail_views
import job_store
import scan_views
import schedule
import settings_store
import settings_ui
import web
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from version import VERSION

log = logging.getLogger("ripaudit")


@asynccontextmanager
async def lifespan(_app):
    job_store.initialize()
    try:
        auth_store.ensure_setup_token()
    except OSError:
        log.error("/config is not writable, so setup cannot be completed.")
    schedule.start()
    yield
    schedule.stop_timer()


app = FastAPI(title="RipAudit", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"))


@app.middleware("http")
async def shell(request: Request, call_next):
    web.current_path.set(request.url.path)
    web.current_session.set(request.cookies.get(web.COOKIE, ""))
    if request.method == "POST" and request.headers.get("sec-fetch-site") == "cross-site":
        response = JSONResponse({"detail": "Cross-site request refused"}, 403)
    else:
        response = await call_next(request)
    for name, value in web.HEADERS.items():
        response.headers.setdefault(name, value)
    return response


@app.exception_handler(web.SetupRequired)
async def to_setup(_request, _error):
    return RedirectResponse("/setup", status_code=303)


@app.exception_handler(web.LoginRequired)
async def to_login(request, _error):
    target = request.url.path + ("?" + request.url.query if request.url.query else "")
    if request.method != "GET" or target == "/":
        return RedirectResponse("/login", status_code=303)
    return RedirectResponse("/login?" + urlencode({"next": target}), status_code=303)


@app.exception_handler(sqlite3.Error)
async def database_error(_request, error):
    log.error("Database error: %s", error)
    return web.page(
        '<div class="setup"><h1>Results unavailable</h1><p class="finding">The database '
        "could not be read. Check that /state is writable and has free space.</p></div>",
        navigation=False,
        status=503,
    )


@app.get("/health")
def health():
    try:
        with job_store.connect() as db:
            db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone()
    except (sqlite3.Error, OSError):
        return JSONResponse({"status": "database unavailable", "version": VERSION}, 503)
    return {"status": "ok", "version": VERSION}


def login_form(message="", target="/", status=200):
    return web.page(
        f"""
        <div class="setup"><h1>Sign in to RipAudit</h1>{web.banner(message, bad=True)}
        <form method="post" action="/login">
          <input type="hidden" name="next" value="{web.text(target)}">
          <label>Username
            <input name="username" autocomplete="username" required value="admin">
          </label>
          <label>Password
            <input name="password" type="password" autocomplete="current-password"
              required autofocus>
          </label>
          <button class="primary" type="submit">Sign in</button>
        </form></div>
        """,
        navigation=False,
        status=status,
    )


@app.get("/login")
def login_page(request: Request):
    if not auth_store.ready():
        raise web.SetupRequired()
    target = web.safe_next(request.query_params.get("next", "/"))
    if auth_store.session_valid(request.cookies.get(web.COOKIE, "")):
        return RedirectResponse(target, status_code=303)
    return login_form(target=target)


@app.post("/login")
async def login(request: Request):
    if not auth_store.ready():
        raise web.SetupRequired()
    fields = await web.read_form(request)
    target = web.safe_next(fields.raw("next") or "/")
    client = request.client.host if request.client else ""
    if auth_store.blocked(client):
        return login_form("Too many attempts. Wait five minutes.", target, 429)
    if not await run_in_threadpool(
        auth_store.verify, fields.get("username"), fields.raw("password")
    ):
        auth_store.failed(client)
        log.warning("Failed sign-in from %s", client)
        return login_form("The username or password is not correct.", target, 401)
    auth_store.succeeded(client)
    response = RedirectResponse(target, status_code=303)
    web.set_session(response, auth_store.open_session())
    return response


@app.post("/logout", dependencies=[Depends(web.require_login)])
def logout(request: Request, _fields=Depends(web.signed_form)):
    auth_store.close_session(request.cookies.get(web.COOKIE, ""))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(web.COOKIE)
    return response


def setup_form(message="", fields=None, status=200):
    fields = fields or web.Fields({})
    return web.page(
        f"""
        <div class="setup"><h1>Set up RipAudit</h1>{web.banner(message, bad=True)}
        <p class="finding">Read the one-time setup token from <code>setup-token</code> in
          the folder mapped to /config. It is not shown here.</p>
        <form method="post" action="/setup" autocomplete="off">
          <label>Setup token
            <input name="setup_token" type="password" required>
          </label>
          <label>Admin password, {auth_store.MINIMUM_LENGTH} characters or more
            <input name="password" type="password" autocomplete="new-password" required>
          </label>
          <label>Confirm password
            <input name="confirm_password" type="password" autocomplete="new-password" required>
          </label>
          <label>Plex URL
            <input name="plex_url" type="url" required placeholder="http://plex-host:32400"
              value="{web.text(fields.get("plex_url"))}">
          </label>
          <label>Movie library IDs
            <input name="library_ids" required value="{web.text(fields.get("library_ids", "1"))}">
          </label>
          <label>Plex token
            <input name="plex_token" type="password" required>
          </label>
          <label>TMDB API Read Access Token
            <input name="tmdb_token" type="password" required>
          </label>
          <button class="primary" type="submit">Create account and save settings</button>
        </form></div>
        """,
        navigation=False,
        status=status,
    )


@app.get("/setup")
def setup_page():
    if auth_store.ready():
        raise HTTPException(status_code=404)
    try:
        auth_store.ensure_setup_token()
    except OSError:
        return setup_form(
            "RipAudit cannot write to /config. Check the folder mapping and its permissions."
        )
    return setup_form()


@app.post("/setup")
async def setup_submit(request: Request):
    if auth_store.ready():
        raise HTTPException(status_code=404)
    fields = await web.read_form(request)
    client = request.client.host if request.client else ""
    if auth_store.blocked(client):
        return setup_form("Too many attempts. Wait five minutes.", fields, 429)
    if not auth_store.setup_token_matches(fields.get("setup_token")):
        auth_store.failed(client)
        return setup_form("The setup token is not correct.", fields, 422)
    password = fields.raw("password")
    try:
        auth_store.check_password(password)
        if password != fields.raw("confirm_password"):
            raise ValueError("The two passwords are different.")
        settings_store.save(
            {
                "plex_url": fields.get("plex_url"),
                "plex_token": fields.get("plex_token"),
                "tmdb_token": fields.get("tmdb_token"),
                "library_ids": settings_store.parse_libraries(fields.get("library_ids")),
            }
        )
        if not schedule.configured():
            schedule.save(schedule.NEW_INSTALL_HOURS)
        await run_in_threadpool(auth_store.save_password, password)
        auth_store.clear_setup_token()
    except ValueError as error:
        return setup_form(str(error), fields, 422)
    except OSError:
        return setup_form("RipAudit cannot write to /config. Check its permissions.", fields, 500)
    response = RedirectResponse("/settings?done=setup", status_code=303)
    web.set_session(response, auth_store.open_session())
    return response


scan_views.install(app)
settings_ui.install(app)
detail_views.install(app)
audit_views.install(app)
