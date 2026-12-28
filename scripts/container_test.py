"""Install, update and roll back the container on one set of folders.

    python scripts/container_test.py IMAGE [PREVIOUS_IMAGE]

With a previous image, its settings, results and checks must still be there after the
update, and the previous image must still run on the same folders afterwards. The
container settings are the ones from the Unraid template; only the network differs, so
that the container can reach the mock Plex and TMDB on this machine.
"""

import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import mock_services

ENGINE = os.environ.get("CONTAINER_ENGINE", "docker").split()
NAME = "ripaudit-container-test"
PORT = 18787
URL = f"http://127.0.0.1:{PORT}"
PASSWORD = "correct-horse-battery"
SEED = """
import json, job_store, validations
row = {"title": "Kept Check", "year": "2007", "edition": "", "rating_key": "42", "version": 1,
       "status": "SHORT_REVIEW", "actual_minutes": 48.05, "expected_minutes": 122,
       "short_by_minutes": 73.95, "files": "/data/movies/kept.mkv", "tmdb_id": "1",
       "file_fingerprint": "/data/movies/kept.mkv|100|200", "note": ""}
other = dict(row, title="Open Gap", rating_key="43")
now = job_store.timestamp()
with job_store.connect() as db:
    db.execute("INSERT INTO jobs(id,status,created_at,started_at,finished_at,completed) "
               "VALUES (?,'completed',?,?,?,2)", ("e" * 32, now, now, now))
    for item in (row, other):
        db.execute("INSERT INTO results(job_id,created_at,payload) VALUES (?,?,?)",
                   ("e" * 32, now, json.dumps(item)))
validations.set_validated(row)
"""


def engine(*arguments, check=True):
    done = subprocess.run([*ENGINE, *arguments], capture_output=True, text=True)
    if check and done.returncode:
        raise SystemExit(f"{' '.join(arguments[:3])} failed:\n{done.stderr}")
    return done.stdout.strip()


class Browser:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.http = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.jar)
        )

    def get(self, path, **fields):
        data = urllib.parse.urlencode(fields).encode() if fields else None
        try:
            with self.http.open(URL + path, data, timeout=30) as reply:
                return reply.read().decode()
        except urllib.error.HTTPError as error:
            return f"HTTP {error.code}: {error.read().decode()}"

    def sign_in(self):
        return self.get("/login", username="admin", password=PASSWORD)

    def post(self, path, **fields):
        token = re.search(r'name="token" value="([0-9a-f]+)"', self.get("/settings"))[1]
        return self.get(path, token=token, **fields)


def expect(what, condition, detail=""):
    print(("ok    " if condition else "FAIL  ") + what, flush=True)
    if not condition:
        print(str(detail)[:2000])
        print(engine("logs", "--tail", "40", NAME, check=False))
        raise SystemExit(1)


def run(image, root, tmdb, *options):
    engine("rm", "-f", NAME, check=False)
    engine(
        *("run", "-d", "--name", NAME, "--network", "host"),
        *("-e", "TZ=America/Chicago", "-e", f"RIPAUDIT_PORT={PORT}"),
        *("-e", f"RIPAUDIT_TMDB_URL={tmdb}/3"),
        *("-v", f"{root}/config:/config", "-v", f"{root}/state:/state"),
        *("-v", f"{root}/reports:/reports:ro", "-v", f"{root}/media:/data:ro"),
        *options,
        image,
    )
    for _ in range(60):
        try:
            with urllib.request.urlopen(URL + "/health", timeout=2) as reply:
                return json.load(reply)["version"]
        except (OSError, ValueError):
            time.sleep(0.5)
    expect(f"{image} starts", False)


def shell(command):
    return engine("exec", NAME, "sh", "-c", command)


def set_up(plex):
    token = shell("cat /config/setup-token")
    return Browser().get(
        "/setup",
        setup_token=token,
        password=PASSWORD,
        confirm_password=PASSWORD,
        plex_url=plex,
        library_ids="1",
        plex_token=mock_services.PLEX_TOKEN,
        tmdb_token=mock_services.TMDB_TOKEN,
    )


def scan(browser):
    browser.post("/jobs/start")
    for _ in range(120):
        if "Open the running scan" not in browser.get("/jobs"):
            return json.loads(browser.get("/inventory.json"))["results"]
        time.sleep(0.5)
    expect("the scan finishes", False)


def check_user(owner="99:100"):
    uid, gid = owner.split(":")
    ids = shell("awk '/^(Uid|Gid):/{print $2}' /proc/1/status").split()
    expect(f"runs as {owner}", ids == [uid, gid], ids)
    wrong = shell(f"find /config /state ! \\( -uid {uid} -gid {gid} \\)")
    expect("owns its files", not wrong, wrong)
    health = shell(
        "python -c 'import urllib.request as u;"
        f'print(u.urlopen("http://127.0.0.1:{PORT}/health").status)\''
    )
    expect("passes its health check", health == "200", health)


def main():
    image, previous = sys.argv[1], (sys.argv[2:] + [""])[0]
    root = Path(tempfile.mkdtemp(prefix="ripaudit-container-"))
    for name in ("config", "state", "reports", "media"):
        (root / name).mkdir()
    root.chmod(0o755)
    mock_services.write_media(root / "media")
    for item in (root / "media" / "movies").iterdir():
        os.utime(item, (1_700_000_000, 1_700_000_000))
    before = sorted((p.name, p.stat().st_mtime_ns) for p in (root / "media").rglob("*"))
    server = mock_services.start(mock_services.Services())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    mock = f"http://127.0.0.1:{server.server_port}"
    try:
        browser = Browser()
        if previous:
            old = run(previous, root, mock)
            print(f"Installed {old}")
            set_up(mock)
            engine("exec", NAME, "python", "-c", SEED)
            print(f"Updated to {run(image, root, mock)}")
            check_user()
            expect("keeps the password", "Open Gap" in browser.sign_in())
            home = browser.get("/")
            expect("keeps good to go checks", "Kept Check" not in home, home)
            expect("keeps the results", "Kept Check" in browser.get("/?show_validated=1"))
            copies = shell("ls /state | grep -c bak || true")
            expect("backs up an older database", copies == "1" or "0.2." not in old, copies)
        else:
            print(f"Installed {run(image, root, mock)}")
            check_user()
            expect("sets up", "Sign out" in (set_up(mock) + browser.sign_in()))
        for provider in ("plex", "tmdb"):
            page = browser.post("/settings/test", provider=provider)
            expect(f"connects to {provider}", "connection succeeded" in page, page)
        results = {row["title"]: row["status"] for row in scan(browser)}
        expect("scans", results.get("Copper Harbor") == "SHORT_REVIEW", results)
        expect("finds unlisted files", "NOT_IN_PLEX" in results.values(), results)
        after = sorted((p.name, p.stat().st_mtime_ns) for p in (root / "media").rglob("*"))
        expect("leaves media unchanged", before == after)
        run(image, root, mock)
        expect("stays signed in when recreated", "Copper Harbor" in browser.get("/"))
        start = time.time()
        engine("stop", "-t", "20", NAME)
        expect("stops cleanly", time.time() - start < 15, time.time() - start)
        run(image, root, mock, "-e", "PUID=1234", "-e", "PGID=1235")
        check_user("1234:1235")
        run(image, root, mock, "--user", "1234:1235", "--read-only", "--tmpfs", "/tmp")
        check_user("1234:1235")
        expect("runs locked down", "Copper Harbor" in browser.get("/"))
        if previous:
            print(f"Rolled back to {run(previous, root, mock)}")
            count = engine(
                *("exec", NAME, "python", "-c"),
                "import job_store\nwith job_store.connect() as db: print(db.execute('SELECT COUNT(*) FROM results').fetchone()[0],"
                "db.execute('SELECT COUNT(*) FROM validations').fetchone()[0])",
            )
            expect("the previous release reads the data", count.endswith(" 1"), count)
    finally:
        engine("rm", "-f", NAME, check=False)
        server.shutdown()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
