"""Stand-ins for Plex and TMDB, for tests and screenshots only.

They answer the same paths in the same formats RipAudit reads, using made-up movies.
They do not prove that a real Plex server or TMDB account works.

    python scripts/mock_services.py --media /tmp/media --port 9999
"""

import argparse
import json
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import quoteattr

PLEX_TOKEN = "plex-secret"
TMDB_TOKEN = "tmdb-secret"

# title, year, TMDB ID, TMDB minutes, measured minutes, file name
MOVIES = [
    ("Copper Harbor", 2007, 101, 122, 48.1, "Copper Harbor (2007).mkv"),
    ("The Night Ferry", 1998, 102, 131, 96.2, "The Night Ferry (1998).mkv"),
    ("Paper Lanterns", 2014, 103, 24, 19.5, "Paper Lanterns (2014).mkv"),
    ("Signal Hill", 2011, 104, 104, 100.6, "Signal Hill (2011).mkv"),
    ("A Quiet Orchard", 2003, 105, 118, 117.4, "A Quiet Orchard (2003).mkv"),
    ("Northbound", 2019, 106, 96, 95.8, "Northbound (2019).mkv"),
    ("Iron Tide", 2001, 107, 137, 171.3, "Iron Tide (2001).mkv"),
    ("Glass Meridian", 2022, 108, None, 101.2, "Glass Meridian (2022).mkv"),
    ("<b>Tom & Jen</b>", 2005, 109, 90, 90.1, "Tom & Jen (2005).mkv"),
]


# A second, better copy of a movie: title, file name, picture size, audio layout
HDR = "setparams=color_trc=smpte2084"
BETTER = ("Northbound", "Northbound (2019) 2160p.mkv", "3840x1600", "5.1")


def write_better(folder, minutes=95.8):
    target = Path(folder) / "movies" / BETTER[1]
    subprocess.run(
        [
            *("ffmpeg", "-v", "error", "-y"),
            *("-f", "lavfi", "-i", f"color=black:s={BETTER[2]}:r=1/6,{HDR}"),
            *("-f", "lavfi", "-i", f"anullsrc=cl={BETTER[3]}:r=8000"),
            *("-t", str(minutes * 60), "-c:v", "mpeg4", "-metadata:s:v:0", "BPS-eng=50000000"),
            *("-c:a", "flac", "-metadata:s:a:0", "language=eng", str(target)),
        ],
        check=True,
    )
    return target


def write_media(folder):
    """Tiny real MKV files whose length is the measured runtime."""
    movies = Path(folder) / "movies"
    movies.mkdir(parents=True, exist_ok=True)
    names = [(movie[5], movie[4]) for movie in MOVIES] + [("Unlisted Reel (1987).mkv", 88)]
    for name, minutes in names:
        target = movies / name
        if target.exists():
            continue
        cues = target.with_suffix(".srt")
        cues.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nstart\n\n"
            f"2\n{stamp(minutes * 60 - 1)} --> {stamp(minutes * 60)}\nend\n"
        )
        subprocess.run(
            [
                *("ffmpeg", "-v", "error", "-y"),
                *("-f", "lavfi", "-i", "color=black:s=320x180:r=1/6"),
                *("-i", str(cues), "-t", str(minutes * 60)),
                *("-c:v", "mpeg4", "-c:s", "srt", "-metadata:s:s:0", "language=eng"),
                str(target),
            ],
            check=True,
        )
        cues.unlink()
    return movies


def stamp(seconds):
    whole = int(seconds)
    thousandths = round((seconds - whole) * 1000)
    return f"{whole // 3600:02}:{whole // 60 % 60:02}:{whole % 60:02},{thousandths:03}"


class Services:
    """Mutable behaviour, so a test can break one part at a time."""

    def __init__(self, folder="/data/movies"):
        self.folder = folder
        self.movies = list(MOVIES)
        self.versions = {}
        self.streams = {}  # file name: the streams Plex has stored for it
        self.plex_down = False
        self.tmdb_down = False
        self.rate_limits = 0
        self.calls = []
        self.messages = []
        self.notify_code = 200

    def media(self, number, name):
        path = quoteattr(f"{self.folder}/{name}")
        streams = self.streams.get(name, "")
        return f'<Media id="{number}"><Part file={path} size="5000">{streams}</Part></Media>'

    def video(self, index, detail=False):
        title, year, tmdb, _expected, _actual, name = self.movies[index]
        extra = self.versions.get(title)
        second = self.media(f"{index}b", extra) if extra else ""
        guid = f'<Guid id="tmdb://{tmdb}"/>' if detail else ""
        return (
            f"<Video ratingKey={quoteattr(str(500 + index))} title={quoteattr(title)} "
            f'year="{year}" type="movie" addedAt="{1700000000 + index * 86400}">'
            f"{self.media(index, name)}{second}{guid}</Video>"
        )

    def plex(self, path, query):
        if path == "/library/sections":
            return (
                '<MediaContainer><Directory key="1" type="movie" title="Movies">'
                f'<Location path={quoteattr(self.folder)}/></Directory><Directory key="2" '
                'type="show" title="TV"/></MediaContainer>'
            )
        if path == "/library/sections/1/all":
            start = int(query.get("X-Plex-Container-Start", ["0"])[0])
            size = int(query.get("X-Plex-Container-Size", ["100"])[0])
            total = len(self.movies)
            videos = "".join(self.video(i) for i in range(start, min(total, start + size)))
            return f'<MediaContainer totalSize="{total}">{videos}</MediaContainer>'
        if path.startswith("/library/metadata/"):
            index = int(path.rsplit("/", 1)[1]) - 500
            if 0 <= index < len(self.movies):
                return f"<MediaContainer>{self.video(index, True)}</MediaContainer>"
        return None

    def tmdb(self, path):
        if path == "/3/configuration":
            return {"images": {}}
        if path.startswith("/3/movie/"):
            for title, year, tmdb, expected, _actual, _name in self.movies:
                if path == f"/3/movie/{tmdb}":
                    return {"title": title, "release_date": f"{year}-01-01", "runtime": expected}
        return None


def handler(services):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, code, body=b"", kind="application/json", headers=()):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            services.calls.append(url.path)
            if url.path == "/identity":  # Plex answers this without a token
                return self.reply(200, b"<MediaContainer/>", "application/xml")
            if url.path.startswith("/library/"):
                if services.plex_down:
                    return self.reply(500)
                if self.headers.get("X-Plex-Token") != PLEX_TOKEN:
                    return self.reply(401)
                body = services.plex(url.path, parse_qs(url.query))
                if body is None:
                    return self.reply(404)
                return self.reply(200, body.encode(), "application/xml")
            if url.path.startswith("/3/"):
                if services.tmdb_down:
                    return self.reply(503)
                if services.rate_limits:
                    services.rate_limits -= 1
                    return self.reply(429, headers=[("Retry-After", "0")])
                if self.headers.get("Authorization") != "Bearer " + TMDB_TOKEN:
                    return self.reply(401)
                body = services.tmdb(url.path)
                if body is None:
                    return self.reply(404)
                return self.reply(200, json.dumps(body).encode())
            return self.reply(404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            services.messages.append((self.path, dict(self.headers), body.decode()))
            self.reply(services.notify_code)

    return Handler


def start(services, host="127.0.0.1", port=0):
    return ThreadingHTTPServer((host, port), handler(services))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--media", required=True)
    parser.add_argument("--folder", default="/data/movies", help="path Plex reports")
    parser.add_argument("--port", type=int, default=9999)
    options = parser.parse_args()
    write_media(options.media)
    print("Ready", flush=True)
    start(Services(options.folder), port=options.port).serve_forever()


if __name__ == "__main__":
    main()
