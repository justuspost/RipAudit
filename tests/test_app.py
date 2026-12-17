import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "app"
os.sys.path.insert(0, str(ROOT))

TMP = tempfile.TemporaryDirectory()
BASE = Path(TMP.name)
os.environ["RIPAUDIT_CONFIG"] = str(BASE / "config.json")
os.environ["RIPAUDIT_AUTH"] = str(BASE / "web-auth.json")
os.environ["RIPAUDIT_SETUP_TOKEN"] = str(BASE / "setup-token")
os.environ["RIPAUDIT_STATE"] = str(BASE / "state" / "ripaudit.sqlite3")
os.environ["RIPAUDIT_REPORTS"] = str(BASE / "reports")
os.environ["RIPAUDIT_MEDIA"] = str(BASE / "media")
os.environ["RIPAUDIT_TIMER"] = "0"
(BASE / "media").mkdir()
(BASE / "reports").mkdir()

import audit_views  # noqa: E402
import auth_store  # noqa: E402
import engine  # noqa: E402
import job_store  # noqa: E402
import schedule  # noqa: E402
import settings_store  # noqa: E402
import validations  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402


def movie(**values):
    return values


class ClockTests(unittest.TestCase):
    def test_decimal_minutes_become_hours_and_minutes(self):
        self.assertEqual(audit_views.clock(107.7), "1:48")
        self.assertEqual(audit_views.clock(48.05), "0:48")
        self.assertEqual(audit_views.clock(122), "2:02")
        self.assertEqual(audit_views.minute_words(107.7), "108 minutes")

    def test_every_result_has_an_explanation(self):
        for status in audit_views.LABELS:
            mark = audit_views.result_mark(status, "example note")
            self.assertIn("role=\"tooltip\"", mark)
            self.assertIn(audit_views.EXPLANATIONS[status][:24], mark)

    def test_shorts_sort_before_longs_and_largest_gap_first(self):
        rows = [
            {"status": "LONG_OR_DIFFERENT_CUT", "title": "Long", "short_by_minutes": -10, "version": 1},
            {"status": "SHORT_REVIEW", "title": "Mild", "short_by_minutes": 6, "version": 1},
            {"status": "SHORT_REVIEW", "title": "Severe", "short_by_minutes": 40, "version": 1},
        ]
        rows.sort(key=audit_views.review_sort_key)
        self.assertEqual([row["title"] for row in rows], ["Severe", "Mild", "Long"])


class ClassificationTests(unittest.TestCase):
    def row(self, actual, expected, error="", warning=False):
        return engine.report_row(
            {
                "movie": movie(title="Example", year="2007", ratingKey="9"),
                "version": 1,
                "files": ["/data/Example.mkv"],
                "minutes": actual,
                "expected": expected,
                "error": error,
                "lookup_error": "",
                "warning": warning,
                "tmdb_id": "1",
                "fingerprint": "/data/Example.mkv|10|20",
            }
        )

    def test_short_review_uses_existing_threshold(self):
        result = self.row(48.05, 122)
        self.assertEqual(result["status"], "SHORT_REVIEW")
        self.assertEqual(result["short_by_minutes"], 73.95)

    def test_small_difference_is_not_a_gap(self):
        result = self.row(117.03, 113)
        self.assertEqual(result["status"], "NO_RUNTIME_ISSUE")

    def test_missing_runtime_is_not_a_gap(self):
        self.assertEqual(self.row(100, None)["status"], "NO_EXPECTED_RUNTIME")

    def test_probe_error_is_not_relabeled(self):
        self.assertEqual(
            self.row(None, 100, error="FILE_MISSING")["status"],
            "FILE_CHECK_ERROR",
        )


class SettingsTests(unittest.TestCase):
    def test_summary_does_not_return_tokens(self):
        settings_store.save(
            {
                "plex_url": "http://plex.local:32400",
                "plex_token": "plex-secret",
                "tmdb_token": "tmdb-secret",
                "library_ids": ["1", "1", "2"],
            }
        )
        summary = settings_store.public_summary()
        self.assertNotIn("plex-secret", json.dumps(summary))
        self.assertNotIn("tmdb-secret", json.dumps(summary))
        self.assertEqual(summary["library_ids"], ["1", "2"])
        self.assertTrue(summary["plex_token_configured"])

    def test_credentials_in_url_are_rejected(self):
        with self.assertRaises(ValueError):
            settings_store.validate(
                {
                    "plex_url": "http://user:pass@plex.local:32400",
                    "plex_token": "token",
                    "tmdb_token": "token",
                    "library_ids": ["1"],
                }
            )


class ValidationTests(unittest.TestCase):
    def test_changed_file_is_a_different_validation(self):
        job_store.initialize()
        original = {
            "title": "3:10 to Yuma",
            "rating_key": "42",
            "version": 1,
            "files": "/data/Yuma.mkv",
            "file_fingerprint": "/data/Yuma.mkv|100|200",
        }
        replaced = dict(original, file_fingerprint="/data/Yuma.mkv|300|400")
        validations.set_validated(original)
        self.assertIn(validations.identity(original), validations.validated_ids())
        self.assertNotIn(validations.identity(replaced), validations.validated_ids())
        validations.clear_validated(original)
        self.assertNotIn(validations.identity(original), validations.validated_ids())


class ProbeTests(unittest.TestCase):
    def test_path_outside_media_is_rejected(self):
        outside = BASE / "outside.mkv"
        outside.write_bytes(b"nope")
        with self.assertRaisesRegex(RuntimeError, "PATH_OUTSIDE_MEDIA_MOUNT"):
            engine.probe_minutes(str(outside))

    def test_recent_file_is_deferred(self):
        recent = BASE / "media" / "recent.mkv"
        recent.write_bytes(b"nope")
        with self.assertRaisesRegex(RuntimeError, "RECENT_FILE_DEFERRED"):
            engine.probe_minutes(str(recent))


class WebTests(unittest.TestCase):
    def setUp(self):
        auth_store.save_password("correct-horse")
        settings_store.save(
            {
                "plex_url": "http://plex.local:32400",
                "plex_token": "plex-secret",
                "tmdb_token": "tmdb-secret",
                "library_ids": ["1"],
            }
        )
        job_store.initialize()
        payload = {
            "title": "3:10 to Yuma",
            "year": "2007",
            "edition": "",
            "rating_key": "42",
            "version": 1,
            "status": "SHORT_REVIEW",
            "actual_minutes": 48.05,
            "expected_minutes": 122,
            "short_by_minutes": 73.95,
            "files": "/data/Yuma.mkv",
            "file_fingerprint": "/data/Yuma.mkv|100|200",
            "tmdb_id": "1",
            "note": "",
        }
        with job_store.connect() as db:
            db.execute("DELETE FROM results")
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM validations")
            db.execute(
                "INSERT INTO jobs(id,status,created_at,finished_at,movie_limit,completed) "
                "VALUES (?,?,?,?,?,?)",
                ("a" * 32, "completed", job_store.timestamp(), job_store.timestamp(), 0, 1),
            )
            db.execute(
                "INSERT INTO results(job_id,created_at,payload) VALUES (?,?,?)",
                ("a" * 32, job_store.timestamp(), json.dumps(payload)),
            )
        self.client = TestClient(main.app)
        self.auth = ("admin", "correct-horse")

    def test_connection_result_sits_beside_its_button(self):
        page = self.client.get("/settings?tested=tmdb", auth=self.auth)
        self.assertEqual(page.status_code, 200)
        self.assertLess(
            page.text.index("Test TMDB"),
            page.text.index("TMDB connection succeeded."),
        )
        self.assertNotIn(
            'role="status">TMDB connection succeeded.',
            page.text.split("Connection tests")[0],
        )

    def test_health_has_no_secrets(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertNotIn("plex-secret", response.text)

    def test_gap_can_be_validated_and_hidden(self):
        page = self.client.get("/", auth=self.auth)
        self.assertEqual(page.status_code, 200)
        self.assertIn("3:10 to Yuma", page.text)
        self.assertIn("Validated — good to go", page.text)
        self.assertNotIn("plex-secret", page.text)
        self.assertNotIn("tmdb-secret", page.text)
        identity = validations.identity(
            {
                "rating_key": "42",
                "version": 1,
                "file_fingerprint": "/data/Yuma.mkv|100|200",
            }
        )
        saved = self.client.post(
            "/validations",
            data={
                "token": main.action_token,
                "identity": identity,
                "validated": "1",
                "next": "/",
            },
            auth=self.auth,
            follow_redirects=False,
        )
        self.assertEqual(saved.status_code, 303)
        hidden = self.client.get("/", auth=self.auth)
        self.assertNotIn("3:10 to Yuma", hidden.text)
        shown = self.client.get("/?show_validated=1", auth=self.auth)
        self.assertIn("3:10 to Yuma", shown.text)
        inventory = self.client.get("/inventory", auth=self.auth)
        self.assertIn("3:10 to Yuma", inventory.text)
        self.assertIn("checked", inventory.text)

    def test_settings_save_keeps_blank_token(self):
        response = self.client.post(
            "/settings/save",
            data={
                "token": main.action_token,
                "plex_url": "http://plex.local:32400",
                "library_ids": "1, 4",
                "plex_token": "",
                "tmdb_token": "",
            },
            auth=self.auth,
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)
        self.assertIn("saved=1", response.headers["location"])
        stored = settings_store.load()
        self.assertEqual(stored["plex_token"], "plex-secret")
        self.assertEqual(stored["library_ids"], ["1", "4"])

    def test_password_change_requires_current_password(self):
        rejected = self.client.post(
            "/settings/password",
            data={
                "token": main.action_token,
                "current_password": "wrong-password",
                "new_password": "new-password",
                "confirm_password": "new-password",
            },
            auth=self.auth,
            follow_redirects=False,
        )
        self.assertIn("error=password", rejected.headers["location"])
        self.assertTrue(auth_store.verify("admin", "correct-horse"))

    def test_open_redirect_is_rejected(self):
        identity = validations.identity(
            {
                "rating_key": "42",
                "version": 1,
                "file_fingerprint": "/data/Yuma.mkv|100|200",
            }
        )
        response = self.client.post(
            "/validations",
            data={
                "token": main.action_token,
                "identity": identity,
                "validated": "1",
                "next": "https://example.test",
            },
            auth=self.auth,
            follow_redirects=False,
        )
        self.assertTrue(response.headers["location"].startswith("/"))
        self.assertNotIn("example.test", response.headers["location"])


class SetupTests(unittest.TestCase):
    def test_missing_auth_redirects_to_setup(self):
        auth = Path(os.environ["RIPAUDIT_AUTH"])
        if auth.exists():
            auth.unlink()
        token = Path(os.environ["RIPAUDIT_SETUP_TOKEN"])
        if token.exists():
            token.unlink()
        client = TestClient(main.app)
        response = client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/setup")
        self.assertTrue(token.is_file())
        self.assertEqual(token.stat().st_mode & 0o777, 0o600)
        page = client.get("/setup")
        self.assertNotIn(token.read_text().strip(), page.text)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        job_store.initialize()
        with job_store.connect() as db:
            db.execute("DELETE FROM jobs")
        path = schedule.paths.schedule_file()
        if path.exists():
            path.unlink()

    def test_invalid_intervals_are_rejected(self):
        for value in ("", "1.5", "-1", "8761", "daily", "24 hours"):
            with self.assertRaises(ValueError):
                schedule.parse_hours(value)

    def test_zero_turns_the_timer_off(self):
        schedule.save(0)
        self.assertIsNone(schedule.due())
        self.assertFalse(schedule.tick(lambda limit: (_ for _ in ()).throw(AssertionError(limit))))
        self.assertIn("Timer is off", schedule.status_text())

    def test_next_scan_counts_from_the_last_full_scan(self):
        started = "2026-12-17T12:00:00+00:00"
        with job_store.connect() as db:
            db.execute(
                "INSERT INTO jobs(id,status,created_at,started_at,movie_limit) VALUES (?,?,?,?,?)",
                ("b" * 32, "completed", started, started, 0),
            )
        schedule.save(24)
        now = schedule.parse_time("2026-12-17T14:00:00+00:00")
        moment = schedule.due(now)
        self.assertEqual(moment, schedule.parse_time("2026-12-18T12:00:00+00:00"))
        self.assertIn("22 hours", schedule.status_text(now))

    def test_overdue_timer_starts_one_full_scan(self):
        started = "2026-12-17T12:00:00+00:00"
        with job_store.connect() as db:
            db.execute(
                "INSERT INTO jobs(id,status,created_at,started_at,movie_limit) VALUES (?,?,?,?,?)",
                ("c" * 32, "completed", started, started, 0),
            )
        settings_store.save(
            {
                "plex_url": "http://plex.local:32400",
                "plex_token": "plex-secret",
                "tmdb_token": "tmdb-secret",
                "library_ids": ["1"],
            }
        )
        schedule.save(1)
        calls = []
        now = schedule.parse_time("2026-12-17T14:00:00+00:00")
        self.assertTrue(schedule.tick(calls.append, now))
        self.assertEqual(calls, [0])

    def test_busy_scan_is_not_treated_as_started(self):
        schedule.save(1)
        now = schedule.parse_time("2026-12-17T14:00:00+00:00")
        with job_store.connect() as db:
            db.execute(
                "INSERT INTO jobs(id,status,created_at,started_at,movie_limit) VALUES (?,?,?,?,?)",
                ("d" * 32, "completed", "2026-12-17T12:00:00+00:00", "2026-12-17T12:00:00+00:00", 0),
            )
        self.assertFalse(schedule.tick(lambda _limit: (_ for _ in ()).throw(RuntimeError("busy")), now))


class ScanPageTests(unittest.TestCase):
    def setUp(self):
        auth_store.save_password("correct-horse")
        settings_store.save(
            {
                "plex_url": "http://plex.local:32400",
                "plex_token": "plex-secret",
                "tmdb_token": "tmdb-secret",
                "library_ids": ["1"],
            }
        )
        job_store.initialize()
        self.client = TestClient(main.app)
        self.auth = ("admin", "correct-horse")

    def test_five_movie_test_is_gone(self):
        page = self.client.get("/jobs", auth=self.auth)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("Test five movies", page.text)
        self.assertIn("Hours between full scans", page.text)
        self.assertIn("Save timer", page.text)
        rejected = self.client.post(
            "/jobs/start",
            data={"token": main.action_token, "limit": "5"},
            auth=self.auth,
        )
        self.assertEqual(rejected.status_code, 400)

    def test_timer_can_be_saved(self):
        saved = self.client.post(
            "/jobs/schedule",
            data={"token": main.action_token, "interval_hours": "24"},
            auth=self.auth,
            follow_redirects=False,
        )
        self.assertEqual(saved.status_code, 303)
        page = self.client.get(saved.headers["location"], auth=self.auth)
        self.assertIn("Timer saved.", page.text)
        self.assertIn("Every 24 hours", page.text)
        self.assertEqual(schedule.load()["interval_hours"], 24)


if __name__ == "__main__":
    unittest.main()
