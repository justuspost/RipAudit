import contextlib
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "scripts")]

BASE = Path(tempfile.mkdtemp(prefix="ripaudit-test-"))
MEDIA = BASE / "media"
for name, value in {
    "RIPAUDIT_CONFIG": BASE / "config" / "config.json",
    "RIPAUDIT_AUTH": BASE / "config" / "web-auth.json",
    "RIPAUDIT_SETUP_TOKEN": BASE / "config" / "setup-token",
    "RIPAUDIT_STATE": BASE / "state" / "ripaudit.sqlite3",
    "RIPAUDIT_REPORTS": BASE / "reports",
    "RIPAUDIT_MEDIA": MEDIA,
    "RIPAUDIT_TIMER": "0",
}.items():
    os.environ[name] = str(value)

import auth_store
import connections
import job_store
import main
import mock_services
import settings_store
import worker
from fastapi.testclient import TestClient

PASSWORD = "correct-horse-battery"
auth_store.ITERATIONS = 1000
connections.time = type("Clock", (), {"sleep": staticmethod(lambda _seconds: None)})


def fresh_folders():
    for folder in ("config", "state", "reports", "media"):
        shutil.rmtree(BASE / folder, ignore_errors=True)
        (BASE / folder).mkdir(parents=True)
    auth_store.failures.clear()


class AppCase(unittest.TestCase):
    """A clean install talking to the mock Plex and TMDB."""

    media = False

    @classmethod
    def setUpClass(cls):
        cls.library = Path(tempfile.mkdtemp(prefix="ripaudit-media-"))
        cls.addClassCleanup(shutil.rmtree, cls.library, True)
        if cls.media:
            mock_services.write_media(cls.library)
            old = time.time() - 86400
            for item in (cls.library / "movies").iterdir():
                os.utime(item, (old, old))

    def setUp(self):
        fresh_folders()
        if self.media:
            shutil.copytree(self.library, MEDIA, dirs_exist_ok=True)
        self.services = mock_services.Services(str(MEDIA / "movies"))
        server = mock_services.start(self.services)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        connections.TMDB = self.url + "/3"
        job_store.initialize()
        settings_store.save(
            {
                "plex_url": self.url,
                "plex_token": mock_services.PLEX_TOKEN,
                "tmdb_token": mock_services.TMDB_TOKEN,
                "library_ids": ["1"],
            }
        )

    def sign_in(self):
        auth_store.save_password(PASSWORD)
        self.client = TestClient(main.app, follow_redirects=False)
        reply = self.client.post("/login", data={"username": "admin", "password": PASSWORD})
        self.assertEqual(reply.status_code, 303)
        return self.client

    def post(self, path, **fields):
        token = auth_store.form_token(self.client.cookies["ripaudit_session"])
        return self.client.post(path, data={"token": token, **fields})

    def scan(self):
        job_id = worker.start_job()
        for _ in range(600):
            with contextlib.suppress(TypeError), job_store.connect() as db:
                job = dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
                if job["finished_at"] and not worker.scan_lock.locked():
                    time.sleep(0.05)
                    return job
            time.sleep(0.05)
        self.fail("The scan did not finish")
