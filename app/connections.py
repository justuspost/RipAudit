import contextlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ATTEMPTS = 3
MAX_WAIT = 30
TMDB = os.environ.get("RIPAUDIT_TMDB_URL", "https://api.themoviedb.org/3")


class RemoteError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """urllib repeats every header on a redirect, tokens included."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            raise urllib.error.HTTPError(req.full_url, code, "Redirected elsewhere", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Plex is on the local network, so a proxy meant for the internet is skipped.
local_http = urllib.request.build_opener(urllib.request.ProxyHandler({}), SameHostRedirect)
public_http = urllib.request.build_opener(SameHostRedirect)


def fetch(opener, request, name, timeout=30, attempts=ATTEMPTS):
    for attempt in range(1, attempts + 1):
        wait = 2**attempt
        try:
            with opener.open(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            error.close()
            problem = RemoteError(f"{name} returned HTTP {error.code}", error.code)
            if error.code != 429 and error.code < 500:
                raise problem from None
            with contextlib.suppress(TypeError, ValueError):
                wait = max(wait, float(error.headers.get("Retry-After", 0)))
        except (OSError, urllib.error.URLError):
            problem = RemoteError(f"{name} could not be reached")
        if attempt == attempts:
            raise problem from None
        time.sleep(min(wait, MAX_WAIT))


def plex(settings, path, attempts=ATTEMPTS):
    request = urllib.request.Request(
        settings["plex_url"].rstrip("/") + path,
        headers={"X-Plex-Token": settings["plex_token"], "Accept": "application/xml"},
    )
    body = fetch(local_http, request, "Plex", attempts=attempts)
    try:
        if b"<!DOCTYPE" in body[:1000]:
            raise ET.ParseError
        return ET.fromstring(body)  # noqa: S314 - the server the user chose
    except ET.ParseError:
        raise RemoteError("Plex did not return library data") from None


def tmdb(settings, path, attempts=ATTEMPTS):
    token = settings["tmdb_token"]
    headers = {"Accept": "application/json"}
    if len(token) == 32:  # the older v3 API key
        path += ("&" if "?" in path else "?") + "api_key=" + urllib.parse.quote(token)
    else:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(TMDB + path, headers=headers)
    try:
        data = json.loads(fetch(public_http, request, "TMDB", attempts=attempts))
    except ValueError:
        raise RemoteError("TMDB did not return movie data") from None
    if not isinstance(data, dict):
        raise RemoteError("TMDB did not return movie data")
    return data


def movie_libraries(settings, attempts=ATTEMPTS):
    return {
        item.get("key", ""): {
            "title": item.get("title", ""),
            "folders": [place.get("path", "") for place in item.findall("Location")],
        }
        for item in plex(settings, "/library/sections", attempts).findall("Directory")
        if item.get("type") == "movie"
    }


def test_plex(settings):
    # /identity answers without a token, so it cannot show that one works.
    try:
        found = movie_libraries(settings, attempts=1)
    except RemoteError as error:
        if error.code in (401, 403):
            raise RemoteError("Plex rejected the stored token.", error.code) from None
        raise
    listed = ", ".join(f"{key} = {item['title']}" for key, item in found.items())
    missing = [key for key in settings["library_ids"] if key not in found]
    if missing:
        raise RemoteError(
            f"Connected, but {', '.join(missing)} is not a movie library. "
            f"Movie libraries: {listed or 'none'}."
        )
    return f"Plex connection succeeded. Movie libraries: {listed}."


def test_tmdb(settings):
    try:
        data = tmdb(settings, "/configuration", attempts=1)
    except RemoteError as error:
        if error.code in (401, 403):
            raise RemoteError("TMDB rejected the stored token.", error.code) from None
        raise
    if "images" not in data:
        raise RemoteError("TMDB did not return configuration data.")
    return "TMDB connection succeeded."
