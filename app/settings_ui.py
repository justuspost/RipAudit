import os
import re
from html import escape

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

import auth_store
import connections
import settings_store
import worker


def install(app, require_login, render, parse_fields, csrf_token):
    @app.get(
        "/settings",
        response_class=HTMLResponse,
        dependencies=[Depends(require_login)],
    )
    def settings_page(request: Request):
        notices = []
        if request.query_params.get("saved") == "1":
            notices.append(
                '<div class="banner" role="status">Settings saved successfully. '
                "The next scan will use the new configuration.</div>"
            )
        if request.query_params.get("password") == "1":
            notices.append(
                '<div class="banner" role="status">Password changed. '
                "Your browser may keep the old password until you sign in again.</div>"
            )
        error = request.query_params.get("error", "")
        messages = {
            "save": "Settings were not saved. Check the URL, library IDs, and token format.",
            "password": "Password was not changed. Check the current password and the new password.",
            "busy": "A scan is active. Wait for it to finish, then reload Settings.",
            "config": "Configuration could not be saved. Check that /config is writable.",
        }
        if error in messages:
            notices.append(f'<div class="banner bad" role="alert">{messages[error]}</div>')

        try:
            current = settings_store.public_summary()
            configured = True
        except Exception:
            current = {
                "plex_url": "",
                "library_ids": [],
                "plex_token_configured": False,
                "tmdb_token_configured": False,
            }
            configured = False

        url = escape(str(current["plex_url"]), quote=True)
        libraries = escape(", ".join(map(str, current["library_ids"])), quote=True)
        token = escape(csrf_token, quote=True)
        busy = worker.scan_lock.locked()
        disabled = "disabled" if busy else ""
        port = escape(os.environ.get("RIPAUDIT_PORT", "8787"))
        plex_status = "Configured" if current["plex_token_configured"] else "Not configured"
        tmdb_status = "Configured" if current["tmdb_token_configured"] else "Not configured"
        tested = request.query_params.get("tested", "")

        def test_result(provider, success, failure):
            if tested == provider:
                return f'<span class="test-result" role="status">{escape(success)}</span>'
            if error == provider:
                return f'<span class="test-result bad" role="alert">{escape(failure)}</span>'
            return ""

        plex_result = test_result(
            "plex",
            "Plex connection succeeded.",
            "Plex connection failed. The saved URL or token was rejected or unreachable.",
        )
        tmdb_result = test_result(
            "tmdb",
            "TMDB connection succeeded.",
            "TMDB connection failed. The saved token was rejected or TMDB was unreachable.",
        )
        missing = (
            "<p>No configuration is stored yet. Enter the Plex and TMDB values to create it.</p>"
            if not configured
            else ""
        )
        busy_notice = (
            "<p>A scan is active. Wait for it to finish, then reload this page before editing connection settings.</p>"
            if busy
            else ""
        )
        return render(
            f"""
            <div class="settings">
            <h1>Settings</h1>
            <p class="finding">Connections, the admin password, and where this container listens.</p>
            {''.join(notices)}{missing}{busy_notice}
            <section class="setting">
              <div>
                <h2>Plex and TMDB</h2>
                <p class="lead">Blank token fields keep the stored credential. Tokens are never sent back to the browser.</p>
              </div>
              <form class="panel" method="post" action="/settings/save" autocomplete="off">
                <input type="hidden" name="token" value="{token}">
                <fieldset {disabled}>
                  <label>Plex URL
                    <input name="plex_url" type="url" required value="{url}">
                  </label>
                  <label>Movie library IDs
                    <input name="library_ids" required value="{libraries}">
                  </label>
                  <p class="status-line">Plex token: {plex_status}</p>
                  <label>Replacement Plex token
                    <input name="plex_token" type="password" autocomplete="new-password">
                  </label>
                  <p class="status-line">TMDB token: {tmdb_status}</p>
                  <label>Replacement TMDB token
                    <input name="tmdb_token" type="password" autocomplete="new-password">
                  </label>
                  <p class="hint">Saving checks the format. Test the saved credentials separately.</p>
                  <button class="primary" type="submit">Save settings</button>
                </fieldset>
              </form>
            </section>
            <section class="setting">
              <div>
                <h2>Connection tests</h2>
                <p class="lead">These use the saved credentials, not unsaved replacements.</p>
              </div>
              <div class="panel">
                <form class="test-line" method="post" action="/settings/test">
                  <input type="hidden" name="token" value="{token}">
                  <input type="hidden" name="provider" value="plex">
                  <button class="secondary" type="submit" {disabled}>Test Plex</button>
                  {plex_result}
                </form>
                <form class="test-line" method="post" action="/settings/test">
                  <input type="hidden" name="token" value="{token}">
                  <input type="hidden" name="provider" value="tmdb">
                  <button class="secondary" type="submit" {disabled}>Test TMDB</button>
                  {tmdb_result}
                </form>
              </div>
            </section>
            <section class="setting">
              <div>
                <h2>Password</h2>
                <p class="lead">The username stays admin. At least 8 characters, no spaces.</p>
              </div>
              <form class="panel" method="post" action="/settings/password" autocomplete="off">
                <input type="hidden" name="token" value="{token}">
                <label>Current password
                  <input name="current_password" type="password" autocomplete="current-password" required>
                </label>
                <label>New password
                  <input name="new_password" type="password" autocomplete="new-password" required>
                </label>
                <label>Confirm new password
                  <input name="confirm_password" type="password" autocomplete="new-password" required>
                </label>
                <button class="primary" type="submit">Change password</button>
              </form>
            </section>
            <section class="setting">
              <div>
                <h2>Network</h2>
                <p class="lead">Listening on port {port} inside the container.</p>
              </div>
              <div class="panel">
                <p class="status-line">The host port is set in Docker or the Unraid template. Changing it recreates the container. This page cannot do that.</p>
                <p class="status-line">TMDB is the runtime source. An IMDb ID from Plex is used only to find the TMDB movie. There is no separate IMDb credential.</p>
              </div>
            </section>
            </div>
            """
        )

    @app.post("/settings/save", dependencies=[Depends(require_login)])
    async def save_settings(request: Request):
        fields = await parse_fields(request)

        def field(name):
            values = fields.get(name, [""])
            if len(values) != 1:
                raise ValueError("Duplicate field")
            return values[0].strip()

        if not worker.scan_lock.acquire(blocking=False):
            return RedirectResponse("/settings?error=busy", status_code=303)
        try:
            if settings_store.ready():
                current = settings_store.load()
            else:
                current = {
                    "plex_url": "",
                    "plex_token": "",
                    "tmdb_token": "",
                    "library_ids": [],
                }
            libraries = [value.strip() for value in field("library_ids").split(",") if value.strip()]
            if not libraries or any(not re.fullmatch(r"[0-9]+", value) for value in libraries):
                raise ValueError("Invalid movie library IDs")
            current["plex_url"] = field("plex_url")
            current["library_ids"] = list(
                dict.fromkeys(str(int(value)) for value in libraries)
            )
            for name in ("plex_token", "tmdb_token"):
                replacement = field(name)
                if replacement:
                    current[name] = replacement
            settings_store.save(current)
        except ValueError:
            return RedirectResponse("/settings?error=save", status_code=303)
        except Exception:
            return RedirectResponse("/settings?error=config", status_code=303)
        finally:
            worker.scan_lock.release()
        return RedirectResponse("/settings?saved=1", status_code=303)

    @app.post("/settings/test", dependencies=[Depends(require_login)])
    async def test_settings(request: Request):
        fields = await parse_fields(request)
        provider = fields.get("provider", [""])[0]
        if provider not in ("plex", "tmdb") or len(fields.get("provider", [])) != 1:
            raise HTTPException(status_code=400, detail="Unknown provider")
        try:
            settings = settings_store.load()
            if provider == "plex":
                connections.test_plex(settings)
            else:
                connections.test_tmdb(settings)
        except Exception:
            return RedirectResponse(f"/settings?error={provider}", status_code=303)
        return RedirectResponse(f"/settings?tested={provider}", status_code=303)

    @app.post("/settings/password", dependencies=[Depends(require_login)])
    async def change_password(request: Request):
        fields = await parse_fields(request)

        def field(name):
            values = fields.get(name, [""])
            if len(values) != 1:
                raise ValueError("Duplicate field")
            return values[0]

        try:
            current_password = field("current_password")
            new_password = field("new_password")
            confirm = field("confirm_password")
            if new_password != confirm:
                raise ValueError("mismatch")
            if not auth_store.verify("admin", current_password):
                raise ValueError("current")
            auth_store.save_password(new_password)
        except ValueError:
            return RedirectResponse("/settings?error=password", status_code=303)
        return RedirectResponse("/settings?password=1", status_code=303)
