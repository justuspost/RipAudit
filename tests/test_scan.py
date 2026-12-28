import support  # noqa: I001
import json
import os
import shutil
import sqlite3
import time
import unittest
from datetime import datetime, timedelta, UTC

import connections
import engine
import inventory
import job_store
import notify
import preferences
import schedule
import validations
import worker

MEDIA = support.MEDIA


class ScanTests(support.AppCase):
    media = True

    def statuses(self):
        _job, rows = inventory.load()
        return {row["title"]: row["status"] for row in rows}

    def test_full_scan(self):
        job = self.scan()
        self.assertEqual((job["status"], job["error"]), ("completed", ""))
        self.assertEqual(
            self.statuses(),
            {
                "Copper Harbor": "SHORT_REVIEW",
                "The Night Ferry": "SHORT_REVIEW",
                "Paper Lanterns": "SHORT_REVIEW",
                "Signal Hill": "SLIGHTLY_SHORT",
                "A Quiet Orchard": "NO_RUNTIME_ISSUE",
                "Northbound": "NO_RUNTIME_ISSUE",
                "Iron Tide": "LONG_OR_DIFFERENT_CUT",
                "Glass Meridian": "NO_EXPECTED_RUNTIME",
                "<b>Tom & Jen</b>": "NO_RUNTIME_ISSUE",
                "Unlisted Reel (1987).mkv": "NOT_IN_PLEX",
            },
        )
        _job, rows = inventory.load()
        row = next(row for row in rows if row["title"] == "Copper Harbor")
        self.assertAlmostEqual(row["actual_minutes"], 48.1, 1)
        self.assertEqual(row["subtitles"], ["eng"])
        self.assertEqual(row["video"], "mpeg4 320x180")
        self.assertEqual(row["library"], "Movies")

    def test_media_is_never_changed(self):
        before = {item: item.stat() for item in MEDIA.rglob("*")}
        self.scan()
        after = {item: item.stat() for item in MEDIA.rglob("*")}
        self.assertEqual(before.keys(), after.keys())
        for item, old in before.items():
            self.assertEqual(
                (old.st_size, old.st_mtime_ns), (after[item].st_size, after[item].st_mtime_ns)
            )

    def test_unchanged_files_are_not_measured_again(self):
        self.scan()
        real, calls = engine.subprocess.run, []
        self.addCleanup(setattr, engine.subprocess, "run", real)
        engine.subprocess.run = lambda *a, **k: calls.append(a) or real(*a, **k)
        self.services.calls.clear()
        target = MEDIA / "movies" / "Northbound (2019).mkv"
        old = time.time() - 7200
        os.utime(target, (old, old))
        self.scan()
        self.assertEqual(len(calls), 1)
        self.assertFalse([call for call in self.services.calls if call.startswith("/3/movie")])

    def test_a_check_ends_when_the_file_changes(self):
        self.scan()
        _job, saved, _row = inventory.find(self.identity("Copper Harbor"))
        validations.set_validated(saved)
        self.scan()
        self.assertTrue(inventory.find(self.identity("Copper Harbor"))[2]["validated"])
        old = time.time() - 7200
        os.utime(MEDIA / "movies" / "Copper Harbor (2007).mkv", (old, old))
        self.scan()
        self.assertFalse(inventory.find(self.identity("Copper Harbor"))[2]["validated"])

    def identity(self, title):
        return next(row["identity"] for row in inventory.load()[1] if row["title"] == title)

    def test_an_unavailable_share_keeps_the_results(self):
        self.scan()
        before = self.statuses()
        for damage in (
            lambda: shutil.rmtree(MEDIA / "movies"),
            lambda: (MEDIA / "other").mkdir(),
        ):
            damage()
            job = self.scan()
            self.assertEqual(job["status"], "failed")
            self.assertIn("previous results were kept", job["error"])
            self.assertEqual(self.statuses(), before)

    def test_one_deleted_file_is_reported(self):
        (MEDIA / "movies" / "Northbound (2019).mkv").unlink()
        self.assertEqual(self.scan()["status"], "completed")
        self.assertEqual(self.statuses()["Northbound"], "FILE_CHECK_ERROR")

    def test_plex_outage_keeps_the_results(self):
        self.scan()
        before = self.statuses()
        self.services.plex_down = True
        self.assertEqual(self.scan()["error"], "Plex returned HTTP 500")
        self.services.plex_down, self.services.movies = False, []
        self.assertIn("Plex returned no movies", self.scan()["error"])
        self.assertEqual(self.statuses(), before)

    def test_tmdb_outage_uses_saved_runtimes(self):
        self.scan()
        before = self.statuses()
        self.services.tmdb_down = True
        with job_store.connect() as db:
            db.execute("UPDATE tmdb_cache SET fetched_at='2020-01-01T00:00:00+00:00'")
        self.assertEqual(self.scan()["status"], "completed")
        self.assertEqual(self.statuses(), before)

    def test_tmdb_outage_on_the_first_scan_is_named(self):
        self.services.tmdb_down = True
        self.scan()
        self.assertEqual(self.statuses()["Copper Harbor"], "TMDB_LOOKUP_ERROR")
        lookups = [call for call in self.services.calls if call.startswith("/3/")]
        self.assertEqual(len(lookups), engine.GIVE_UP * connections.ATTEMPTS)

    def test_plex_failing_midway_keeps_the_results(self):
        self.scan()
        before = self.statuses()
        real = self.services.plex
        self.services.plex = lambda path, query: None if "metadata" in path else real(path, query)
        self.assertIn("stopped answering", self.scan()["error"])
        self.assertEqual(self.statuses(), before)

    def test_rate_limit_is_waited_out(self):
        self.services.rate_limits = 2
        self.scan()
        self.assertNotIn("TMDB_LOOKUP_ERROR", self.statuses().values())

    def test_missing_library_is_explained(self):
        engine.settings_store.save({**engine.settings_store.load(), "library_ids": ["2"]})
        self.assertIn("no movie library with ID 2", self.scan()["error"])

    def test_path_mapping(self):
        self.services.folder = "/mnt/media/films"
        self.assertIn("path mapping", self.scan()["error"])
        prefs = preferences.load()
        prefs["path_mappings"] = [
            {"plex": "/mnt/media", "container": str(MEDIA / "wrong")},
            {"plex": "/mnt/media/films/", "container": str(MEDIA / "movies")},
        ]
        preferences.save(prefs)
        self.assertEqual(self.scan()["status"], "completed")
        self.assertEqual(self.statuses()["Copper Harbor"], "SHORT_REVIEW")
        self.assertEqual(
            engine.local_path("/mnt/media/filmsX/a.mkv"), f"{MEDIA}/wrong/filmsX/a.mkv"
        )

    def test_a_recent_file_waits(self):
        os.utime(MEDIA / "movies" / "Northbound (2019).mkv")
        self.scan()
        self.assertEqual(self.statuses()["Northbound"], "PENDING")

    def test_a_damaged_file_is_an_error(self):
        target = MEDIA / "movies" / "Northbound (2019).mkv"
        target.write_bytes(b"not a movie")
        os.utime(target, (1, 1))
        self.scan()
        _job, rows = inventory.load()
        row = next(row for row in rows if row["title"] == "Northbound")
        self.assertEqual(row["status"], "FILE_CHECK_ERROR")
        self.assertRegex(row["note"], "PROBE_FAILED: .+")

    def test_extras_are_not_listed_as_unindexed(self):
        extras = MEDIA / "movies" / "Northbound" / "Trailers"
        extras.mkdir(parents=True)
        (extras / "one.mkv").write_bytes(b"x")
        (MEDIA / "movies" / "Northbound-trailer.mkv").write_bytes(b"x")
        self.scan()
        self.assertEqual(list(self.statuses().values()).count("PENDING"), 0)

    def test_files_outside_the_media_folder_are_refused(self):
        outside = support.BASE / "outside.mkv"
        outside.write_bytes(b"x")
        (MEDIA / "link.mkv").symlink_to(outside)
        for name in (outside, MEDIA / "link.mkv", MEDIA / ".." / "outside.mkv"):
            with self.assertRaisesRegex(RuntimeError, "PATH_OUTSIDE_MEDIA_MOUNT"):
                engine.probe(str(name))

    def test_measure_again(self):
        self.scan()
        job, saved, _row = inventory.find(self.identity("Copper Harbor"))
        source = MEDIA / "movies" / "A Quiet Orchard (2003).mkv"
        target = MEDIA / "movies" / "Copper Harbor (2007).mkv"
        shutil.copy(source, target)
        os.utime(target, (1000, 1000))
        fresh = worker.recheck(job["id"], saved)
        self.assertAlmostEqual(fresh["actual_minutes"], 117.4, 1)
        self.assertEqual(self.statuses()["Copper Harbor"], "SLIGHTLY_SHORT")

    def test_old_results_are_pruned(self):
        job_store.KEEP_SCANS = 2
        self.addCleanup(setattr, job_store, "KEEP_SCANS", 10)
        for _ in range(4):
            self.scan()
        with job_store.connect() as db:
            kept = db.execute("SELECT COUNT(DISTINCT job_id) FROM results").fetchone()[0]
            jobs = db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        self.assertEqual((kept, jobs), (2, 4))


class NotifyTests(support.AppCase):
    media = True

    def turn_on(self, kind="ntfy", **changes):
        prefs = preferences.load()
        prefs["notify"].update(kind=kind, url=self.url + "/topic", token="tk", **changes)
        preferences.save(prefs)

    def test_only_new_short_files_are_sent_once(self):
        self.scan()
        notify.baseline()
        self.turn_on()
        self.scan()
        self.assertEqual(self.services.messages, [])
        self.services.movies.append(("Late, é", 2024, 110, 120, 88, "Unlisted Reel (1987).mkv"))
        self.scan()
        self.scan()
        self.assertEqual(len(self.services.messages), 1)
        path, headers, body = self.services.messages[0]
        self.assertEqual((path, headers["Authorization"]), ("/topic", "Bearer tk"))
        self.assertIn("1 file is too short", headers["Title"])
        self.assertIn("Late, é (2024): 88 of 120 minutes", body)
        self.assertNotIn("Unlisted Reel", body)

    def test_failed_delivery_is_retried_then_dropped(self):
        self.turn_on("webhook")
        self.services.notify_code = 500
        self.scan()
        now = time.time()
        for _ in range(8):
            now += 100000
            notify.send_pending(now)
        self.assertEqual(len(self.services.messages), notify.MAX_ATTEMPTS)
        self.assertIn("message", json.loads(self.services.messages[0][2]))

    def test_digest_is_daily(self):
        self.turn_on(digest=True, digest_hour=8)
        self.scan()
        self.assertEqual(self.services.messages, [])
        morning = datetime(2026, 1, 2, 7, 0).astimezone()
        for hours in (0, 1, 2):
            notify.tick(morning + timedelta(hours=hours))
        self.assertEqual(len(self.services.messages), 1)

    def test_a_run_of_failures_is_reported_once(self):
        self.turn_on()
        self.services.plex_down = True
        self.scan()
        self.scan()
        self.assertEqual(len(self.services.messages), 1)


class ConnectionTests(support.AppCase):
    def test_plex_test_needs_a_working_token(self):
        settings = engine.settings_store.load()
        self.assertIn("1 = Movies", connections.test_plex(settings))
        with self.assertRaisesRegex(connections.RemoteError, "rejected the stored token"):
            connections.test_plex({**settings, "plex_token": "wrong"})
        with self.assertRaisesRegex(connections.RemoteError, "2 is not a movie library"):
            connections.test_plex({**settings, "library_ids": ["2"]})

    def test_tmdb_test_needs_a_working_token(self):
        settings = engine.settings_store.load()
        connections.test_tmdb(settings)
        with self.assertRaisesRegex(connections.RemoteError, "rejected the stored token"):
            connections.test_tmdb({**settings, "tmdb_token": "wrong"})


class ScheduleTests(support.AppCase):
    def job(self, status, started, finished=None, number=0):
        with job_store.connect() as db:
            db.execute(
                "INSERT INTO jobs(id,status,created_at,started_at,finished_at) VALUES (?,?,?,?,?)",
                (f"{number:032x}", status, started, started, finished),
            )

    def test_intervals(self):
        for value in ("", "1.5", "-1", "8761", "daily", "24 hours"):
            with self.assertRaises(ValueError):
                schedule.parse_hours(value)
        schedule.save(0)
        self.assertIsNone(schedule.due())
        self.assertIn("Timer is off", schedule.status_text())

    def test_next_scan_counts_from_the_last_one(self):
        schedule.save(24)
        self.job("completed", "2026-12-17T12:00:00+00:00", "2026-12-17T13:00:00+00:00")
        now = schedule.parse_time("2026-12-17T14:00:00+00:00")
        self.assertIn("22 hours", schedule.status_text(now))
        calls = []
        self.assertFalse(schedule.tick(calls.append, now))
        self.assertTrue(schedule.tick(calls.append, now + timedelta(hours=22)))
        self.assertEqual(calls, [0])

    def test_a_failed_scan_is_tried_again_within_the_hour(self):
        schedule.save(24)
        self.job("failed", "2026-12-17T12:00:00+00:00", "2026-12-17T12:05:00+00:00")
        self.assertEqual(schedule.due(), schedule.parse_time("2026-12-17T13:05:00+00:00"))

    def test_an_interrupted_scan_resumes(self):
        now = datetime.now(UTC)
        calls = []
        for number in range(3):
            started = (now - timedelta(hours=3 - number)).isoformat()
            self.job("running", started, number=number)
            job_store.initialize()
            schedule.resume(calls.append)
        self.assertEqual(calls, [0, 0])
        self.assertFalse(schedule.resume(calls.append, now + timedelta(hours=1)))


class MigrationTests(unittest.TestCase):
    def setUp(self):
        support.fresh_folders()

    def test_a_0_2_3_database_is_backed_up_and_kept(self):
        path = support.BASE / "state" / "ripaudit.sqlite3"
        db = sqlite3.connect(path)
        db.executescript(job_store.BASE)
        db.execute(
            "INSERT INTO jobs(id,status,created_at,finished_at) VALUES ('a','completed','1','1')"
        )
        payload = json.dumps({"title": "Kept", "rating_key": "1", "version": 1, "files": "/a"})
        db.execute("INSERT INTO results(job_id,created_at,payload) VALUES ('a','1',?)", (payload,))
        db.execute(
            "INSERT INTO validations(identity,validated_at) VALUES (?,?)",
            (validations.identity(json.loads(payload)), "2026-12-17T00:00:00+00:00"),
        )
        db.commit()
        db.close()
        job_store.initialize()
        job_store.initialize()
        copies = list(path.parent.glob("*.bak"))
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].stat().st_mode & 0o777, 0o600)
        self.assertTrue(inventory.load()[1][0]["validated"])
        # The previous release writes only these columns, so it can still run.
        with job_store.connect() as db:
            db.execute(
                "INSERT INTO validations(identity,validated_at,title,year,version,fingerprint) "
                "VALUES ('x','1','','','','')"
            )


if __name__ == "__main__":
    unittest.main()
