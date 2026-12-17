import json
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET


def test_plex(settings):
    url = settings["plex_url"].rstrip("/") + "/identity"
    request = urllib.request.Request(
        url,
        headers={
            "X-Plex-Token": settings["plex_token"],
            "Accept": "application/xml",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = response.read(8192)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Plex returned HTTP {error.code}") from None
    except urllib.error.URLError:
        raise RuntimeError("Plex could not be reached") from None
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        raise RuntimeError("Plex did not return identity data") from None
    if root.tag != "MediaContainer":
        raise RuntimeError("Plex did not return identity data")
    return "Plex connection succeeded."


def test_tmdb(settings):
    request = urllib.request.Request(
        "https://api.themoviedb.org/3/configuration",
        headers={
            "Authorization": "Bearer " + settings["tmdb_token"],
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = response.read(8192)
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise RuntimeError("TMDB rejected the stored token") from None
        raise RuntimeError(f"TMDB returned HTTP {error.code}") from None
    except urllib.error.URLError:
        raise RuntimeError("TMDB could not be reached") from None
    try:
        data = json.loads(payload.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("TMDB did not return configuration data") from None
    if "images" not in data:
        raise RuntimeError("TMDB did not return configuration data")
    return "TMDB connection succeeded."
