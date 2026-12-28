"""Page shell, sessions and form handling shared by every page."""

import json
import os
import secrets
from contextvars import ContextVar
from datetime import datetime
from html import escape
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

import auth_store
import inventory
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from version import VERSION

COOKIE = "ripaudit_session"
FORM_LIMIT = 65536
current_path = ContextVar("current_path", default="/")
current_session = ContextVar("current_session", default="")
NO_STORE = {"Cache-Control": "no-store"}
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "style-src-attr 'unsafe-inline'; img-src 'self'; font-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'self'"
    ),
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
}
MARK = (
    '<svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">'
    '<rect x="3" y="5" width="18" height="14" rx="1.5" fill="none" '
    'stroke="currentColor" stroke-width="1.5"/>'
    '<rect x="6" y="8" width="7" height="8" fill="currentColor"/>'
    "</svg>"
)


class SetupRequired(Exception):
    pass


class LoginRequired(Exception):
    pass


def text(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return escape(str(value).encode("utf-8", "replace").decode(), quote=True)


def when(value):
    """A stored UTC time in the container's time zone."""
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return ""


def require_login(request: Request):
    if not auth_store.ready():
        raise SetupRequired()
    if not auth_store.session_valid(request.cookies.get(COOKIE, "")):
        raise LoginRequired()


def set_session(response, token):
    # The database decides when a session ends, so the cookie outlives it.
    response.set_cookie(
        COOKIE,
        token,
        max_age=400 * 86400,
        httponly=True,
        samesite="lax",
        secure=os.environ.get("RIPAUDIT_SECURE_COOKIE") == "1",
    )


def csrf_field():
    token = auth_store.form_token(current_session.get())
    return f'<input type="hidden" name="token" value="{token}">'


class Fields:
    def __init__(self, values):
        self.values = values

    def get(self, name, default=""):
        """The last value wins, which lets a checkbox follow a hidden 0."""
        return self.values.get(name, [default])[-1].strip()

    def raw(self, name):
        return self.values.get(name, [""])[-1]


async def read_form(request):
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > FORM_LIMIT:
            raise HTTPException(status_code=413)
    return Fields(parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True))


async def signed_form(request: Request):
    """Dependency for every form that changes something."""
    fields = await read_form(request)
    expected = auth_store.form_token(request.cookies.get(COOKIE, ""))
    if not secrets.compare_digest(fields.raw("token").encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Reload the page and try again.")
    return fields


def safe_next(value):
    """Only a path on this site, without the notice flag it may carry."""
    if not isinstance(value, str) or not value.isprintable() or "\\" in value:
        return "/"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or not value.startswith("/") or value.startswith("//"):
        return "/"
    query = [item for item in parse_qsl(parts.query) if item[0] != "validated"]
    return parts.path + ("?" + urlencode(query) if query else "")


def with_flag(target, flag):
    return target + ("&" if "?" in target else "?") + flag


def banner(message, bad=False):
    if not message:
        return ""
    kind, role = (" bad", "alert") if bad else ("", "status")
    return f'<div class="banner{kind}" role="{role}">{text(message)}</div>'


def nav_link(href, label, count=None):
    path = current_path.get()
    current = path == "/" if href == "/" else path.startswith(href)
    attribute = ' aria-current="page"' if current else ""
    chip = f'<span class="count-chip">{count}</span>' if count is not None else ""
    return f'<a href="{href}"{attribute}>{label}{chip}</a>'


def open_gap_count():
    job, rows = inventory.load()
    if job is None:
        return None
    return sum(row["status"] == "SHORT_REVIEW" and not row["validated"] for row in rows)


def page(content, navigation=True, status=200, gaps=False):
    head = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>RipAudit</title>"
        f'<link rel="icon" href="/static/icon.svg?v={VERSION}" type="image/svg+xml">'
        f'<link rel="stylesheet" href="/static/app.css?v={VERSION}">'
        f'<script src="/static/app.js?v={VERSION}" defer></script>'
        "</head><body>"
    )
    if not navigation:
        body = f'<div class="setup-wrap">{content}</div>'
        return HTMLResponse(head + body + "</body></html>", status, headers=NO_STORE)
    if gaps is False:
        gaps = open_gap_count()
    if gaps is None:
        scope = "Plex movie library"
    elif gaps:
        scope = "1 version is too short" if gaps == 1 else f"{gaps} versions are too short"
    else:
        scope = "No open short files"
    body = (
        '<div class="shell"><input id="nav-toggle" class="nav-toggle" type="checkbox" '
        'aria-label="Show menu">'
        f'<aside class="sidebar"><a class="brand" href="/">{MARK}RipAudit</a>'
        '<div class="nav-group"><p class="nav-label">Review</p><nav aria-label="Review">'
        + nav_link("/", "Gaps", gaps)
        + nav_link("/inventory", "Inventory")
        + nav_link("/not-found", "Not found")
        + nav_link("/errors", "Errors")
        + '</nav></div><div class="nav-group"><p class="nav-label">Library</p>'
        '<nav aria-label="Library">'
        + nav_link("/jobs", "Scans")
        + nav_link("/reports", "Reports")
        + nav_link("/settings", "Settings")
        + "</nav></div>"
        '<form class="sign-out" method="post" action="/logout">'
        + csrf_field()
        + '<button class="quiet" type="submit">Sign out</button></form>'
        f"<footer>RipAudit {text(VERSION)}. A runtime flag is not proof of an "
        "incomplete rip, and a match is not proof of a complete one.</footer></aside>"
        '<div class="workspace"><header class="top">'
        '<label class="menu-button" for="nav-toggle">Menu</label>'
        f'<p class="scope">{text(scope)}</p>'
        '<a class="secondary" href="/jobs">Scans</a></header>'
        f"<main>{content}</main></div></div>"
    )
    return HTMLResponse(head + body + "</body></html>", status, headers=NO_STORE)
