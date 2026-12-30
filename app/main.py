import logging
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

import audit_views
import detail_views
import duplicate_views
import job_store
import scan_views
import schedule
import settings_ui
import web
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from version import VERSION

log = logging.getLogger("ripaudit")


@asynccontextmanager
async def lifespan(_app):
    job_store.initialize()
    schedule.start()
    yield
    schedule.stop_timer()


app = FastAPI(title="RipAudit", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"))


@app.middleware("http")
async def shell(request: Request, call_next):
    web.current_path.set(request.url.path)
    if request.method == "POST" and request.headers.get("sec-fetch-site") == "cross-site":
        response = JSONResponse({"detail": "Cross-site request refused"}, 403)
    else:
        response = await call_next(request)
    for name, value in web.HEADERS.items():
        response.headers.setdefault(name, value)
    return response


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


@app.get("/login")
@app.get("/setup")
def old_page():
    """Earlier releases had these pages, so a browser may still open them."""
    return RedirectResponse("/", status_code=303)


scan_views.install(app)
settings_ui.install(app)
detail_views.install(app)
duplicate_views.install(app)
audit_views.install(app)
