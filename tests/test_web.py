import support  # noqa: I001
import csv
import io
import json
import re
import unittest
from html.parser import HTMLParser

import auth_store
import inventory
import job_store
import labels
import main
import preferences
import schedule
import settings_store
import web
from fastapi.testclient import TestClient


class PageCheck(HTMLParser):
    """Every opened tag is closed, and nothing the page policy blocks is used."""

    empty = {"meta", "link", "input", "br", "img", "rect", "path"}

    def __init__(self):
        super().__init__()
        self.open, self.problems = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in self.empty:
            self.open.append(tag)
        for name, value in attrs:
            if name.startswith("on") or (name in ("src", "action") and "//" in (value or "")):
                self.problems.append((tag, name))

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag in self.empty:
            return
        if not self.open or self.open.pop() != tag:
            self.problems.append(("unbalanced", tag))


class WebTests(support.AppCase):
    media = True

    def setUp(self):
        super().setUp()
        self.scan()
        self.sign_in()

    def page(self, path, status=200):
        reply = self.client.get(path)
        self.assertEqual(reply.status_code, status, path)
        check = PageCheck()
        check.feed(reply.text)
        self.assertEqual((check.problems, check.open), ([], []), path)
        self.assertNotIn("plex-secret", reply.text)
        self.assertNotIn("tmdb-secret", reply.text)
        return reply.text

    def row(self, title):
        return next(row for row in inventory.load()[1] if row["title"] == title)

    def test_every_page_renders(self):
        job = inventory.load()[0]["id"]
        paths = ["/", "/inventory", "/not-found", "/errors", "/jobs", "/reports", "/settings"]
        paths += [f"/jobs/{job}", "/?show_validated=1", "/inventory?page=99", "/inventory?page=x"]
        paths += [f"/inventory?sort={key}" for key in ("title", "year", "added", "short", "long")]
        paths += [f"/item/{row['identity']}" for row in inventory.load()[1]]
        for path in paths:
            with self.subTest(path=path):
                self.assertNotIn("<b>Tom", self.page(path))
        self.page("/item/" + "0" * 64, 404)

    def test_home_lists_short_files_first(self):
        text = self.page("/")
        order = ["Copper Harbor", "The Night Ferry", "Paper Lanterns", "Signal Hill", "Iron Tide"]
        found = [text.index(f"<strong>{title}") for title in order]
        self.assertEqual(found, sorted(found))
        self.assertNotIn("Northbound", text)
        self.assertIn("0:48</span><small>48 minutes", text)
        self.assertIn('aria-current="page">Gaps<span class="count-chip">4<', text)

    def test_filters(self):
        text = self.page("/inventory?q=ferry")
        self.assertIn("The Night Ferry", text)
        self.assertNotIn("Copper Harbor", text)
        self.assertIn("1 row", self.page("/inventory?status=LONG_OR_DIFFERENT_CUT"))
        self.assertIn("2 rows", self.page("/inventory?since=2023-11-21"))
        self.assertIn("No titles", self.page("/inventory?library=None"))

    def test_good_to_go(self):
        identity = self.row("Copper Harbor")["identity"]
        reply = self.post(
            "/validations", identity=identity, validated="1", next="/?q=copper&validated=1"
        )
        self.assertEqual(reply.headers["location"], "/?q=copper&validated=1")
        self.assertNotIn("<strong>Copper Harbor", self.page("/"))
        self.assertIn("<strong>Copper Harbor", self.page("/?show_validated=1"))
        self.assertIn("Marked good to go", self.page(f"/item/{identity}"))
        self.post("/validations", identity=identity, validated="0", next="/")
        self.assertIn("<strong>Copper Harbor", self.page("/"))

    def test_disc_runtime(self):
        identity = self.row("Iron Tide")["identity"]
        for bad in ("", "abc", "0", "9999", "1:75"):
            self.assertEqual(self.post(f"/item/{identity}/runtime", minutes=bad).status_code, 422)
        self.post(f"/item/{identity}/runtime", minutes="2:51", note="Extended cut")
        self.assertEqual(self.row("Iron Tide")["status"], "NO_RUNTIME_ISSUE")
        self.assertIn("Extended cut", self.page(f"/item/{identity}"))
        self.post(f"/item/{identity}/runtime", clear="1")
        self.assertEqual(self.row("Iron Tide")["status"], "LONG_OR_DIFFERENT_CUT")

    def test_match_correction(self):
        identity = self.row("Glass Meridian")["identity"]
        self.assertEqual(self.post(f"/item/{identity}/match", movie="999").status_code, 422)
        self.post(f"/item/{identity}/match", movie="https://www.themoviedb.org/movie/104-signal")
        row = self.row("Glass Meridian")
        self.assertEqual((row["expected_minutes"], row["status"]), (104, "SHORT_REVIEW"))
        self.scan()
        self.assertEqual(self.row("Glass Meridian")["expected_minutes"], 104)
        self.post(f"/item/{identity}/match", clear="1")
        self.assertEqual(self.row("Glass Meridian")["status"], "NO_EXPECTED_RUNTIME")

    def test_measure_again(self):
        identity = self.row("Copper Harbor")["identity"]
        reply = self.post(f"/item/{identity}/recheck")
        self.assertEqual(reply.headers["location"], f"/item/{identity}?done=checked")

    def test_exports(self):
        rows = list(csv.DictReader(io.StringIO(self.client.get("/inventory.csv").text)))
        self.assertEqual(len(rows), 10)
        only = self.client.get("/inventory.json?section=gaps&status=SHORT_REVIEW").json()
        self.assertEqual(len(only["results"]), 4)
        self.assertEqual(main.audit_views.safe_cell("=1+1"), "'=1+1")
        self.assertEqual(main.audit_views.safe_cell(-3.5), -3.5)

    def test_diagnostics_hold_nothing_private(self):
        body = self.client.get("/diagnostics.json").text
        for private in ("secret", "127.0.0.1", "Copper", "movies/", "topic"):
            self.assertNotIn(private, body)
        self.assertEqual(json.loads(body)["results"]["SHORT_REVIEW"], 4)

    def test_connection_result_sits_beside_its_button(self):
        text = self.post("/settings/test", provider="tmdb").text
        self.assertRegex(text, r'Test TMDB</button><p class="test-result" role="status">TMDB conn')
        self.assertEqual(text.count("test-result"), 1)
        settings_store.save({**settings_store.load(), "plex_token": "wrong"})
        text = self.post("/settings/test", provider="plex").text
        self.assertRegex(text, r'Test Plex</button><p class="test-result bad".*rejected the stored')

    def test_settings(self):
        reply = self.post("/settings/save", plex_url=self.url, library_ids="1, 4", plex_token="")
        self.assertEqual(reply.status_code, 303)
        self.assertEqual(settings_store.load()["plex_token"], "plex-secret")
        self.assertEqual(settings_store.load()["library_ids"], ["1", "4"])
        reply = self.post("/settings/save", plex_url="ftp://x", library_ids="1")
        self.assertIn("must start with http", reply.text)
        limits = {key: str(value) for key, value in preferences.DEFAULTS["thresholds"].items()}
        self.assertEqual(self.post("/settings/limits", **limits).status_code, 303)
        limits.update(short_minutes="60", short_percent="90")
        self.post("/settings/limits", **limits)
        self.assertEqual(self.row("The Night Ferry")["status"], "NO_RUNTIME_ISSUE")
        self.assertIn("60 minutes or 90 percent", self.page("/inventory?status=SHORT_REVIEW"))
        limits["short_minutes"] = "-1"
        self.assertEqual(self.post("/settings/limits", **limits).status_code, 422)
        files = {"minimum_age_minutes": "5", "check_unindexed": "0", "ignore": "*.tmp"}
        mapping = f"/films => {support.MEDIA}/movies"
        self.assertEqual(
            self.post("/settings/files", path_mappings=mapping, **files).status_code, 303
        )
        self.assertIn("/films =&gt;", self.page("/settings"))
        self.assertEqual(self.post("/settings/files", path_mappings="x", **files).status_code, 422)

    def test_notification_settings(self):
        values = {"kind": "ntfy", "url": self.url + "/t", "digest_hour": "8"}
        reply = self.post("/settings/notify-test", token_value="abc", **values)
        self.assertIn("the test was sent", reply.text)
        self.assertEqual(len(self.services.messages), 1)
        self.scan()
        self.assertEqual(len(self.services.messages), 1)
        self.post("/settings/notify", **values)
        self.assertEqual(preferences.load()["notify"]["token"], "abc")
        self.post("/settings/notify", **{**values, "url": "https://elsewhere.test/t"})
        self.assertEqual(preferences.load()["notify"]["token"], "")

    def test_timer(self):
        self.assertNotIn("Test five movies", self.page("/jobs"))
        self.assertIn(
            "timer=invalid", self.post("/jobs/schedule", interval_hours="x").headers["location"]
        )
        self.post("/jobs/schedule", interval_hours="24")
        self.assertEqual(schedule.load()["interval_hours"], 24)
        self.assertIn("Every 24 hours", self.page("/jobs?timer=saved"))

    def test_scan_from_the_page(self):
        reply = self.post("/jobs/start")
        self.assertRegex(reply.headers["location"], r"^/jobs/[0-9a-f]{32}$")
        self.page(reply.headers["location"])
        while support.worker.scan_lock.locked():
            support.time.sleep(0.05)

    def test_reports(self):
        folder = support.BASE / "reports"
        (folder / "audit-20260101-010101.csv").write_text("title,status\nA,SHORT_REVIEW\n")
        self.assertIn("1 rows, 1 not marked", self.page("/reports"))
        self.assertIn("SHORT", self.client.get("/reports/audit-20260101-010101.csv").text)
        self.assertEqual(self.client.get("/reports/..%2Fconfig%2Fconfig.json").status_code, 404)

    def test_every_result_is_explained(self):
        for status in labels.LABELS:
            mark = labels.result_mark({"status": status, "note": "FILE_MISSING"})
            self.assertIn('role="tooltip"', mark)
            self.assertNotIn("known review category", mark)


class SecurityTests(support.AppCase):
    def test_everything_needs_a_sign_in(self):
        auth_store.save_password(support.PASSWORD)
        client = TestClient(main.app, follow_redirects=False)
        public = {"/health", "/setup", "/login", "/static"}
        for route in main.app.routes:
            if route.path in public:
                continue
            path = re.sub(r"\{.*?\}", "0", route.path)
            for method in route.methods:
                with self.subTest(path=path, method=method):
                    reply = client.request(method, path)
                    self.assertEqual(reply.status_code, 303)
                    self.assertTrue(reply.headers["location"].startswith("/login"))
        basic = client.get("/", auth=("admin", support.PASSWORD))
        self.assertEqual(basic.status_code, 303)

    def test_forms_need_their_token(self):
        self.sign_in()
        for path in ("/jobs/start", "/settings/save", "/logout", "/validations"):
            self.assertEqual(self.client.post(path, data={"token": "x"}).status_code, 403)
        reply = self.client.post("/login", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(reply.status_code, 403)

    def test_session_survives_a_restart_and_ends_on_sign_out(self):
        self.sign_in()
        cookie = self.client.cookies["ripaudit_session"]
        with job_store.connect() as db:
            stored = db.execute("SELECT token_hash FROM sessions").fetchone()[0]
        self.assertNotIn(cookie, stored)
        job_store.initialize()
        again = TestClient(main.app, cookies={"ripaudit_session": cookie}, follow_redirects=False)
        self.assertEqual(again.get("/").status_code, 200)
        self.post("/logout")
        self.assertEqual(again.get("/").status_code, 303)

    def test_cookie_and_headers(self):
        self.sign_in()
        reply = self.client.post("/login", data={"username": "admin", "password": support.PASSWORD})
        for part in ("HttpOnly", "SameSite=lax"):
            self.assertIn(part, reply.headers["set-cookie"])
        page = self.client.get("/")
        self.assertIn("default-src 'none'", page.headers["content-security-policy"])
        self.assertEqual(page.headers["x-content-type-options"], "nosniff")

    def test_repeated_failures_are_locked_out(self):
        auth_store.save_password(support.PASSWORD)
        client = TestClient(main.app)
        for _ in range(auth_store.MAX_FAILURES):
            reply = client.post("/login", data={"username": "admin", "password": "wrong"})
            self.assertEqual(reply.status_code, 401)
        reply = client.post("/login", data={"username": "admin", "password": support.PASSWORD})
        self.assertEqual(reply.status_code, 429)

    def test_password_change(self):
        self.sign_in()
        other = self.client.cookies["ripaudit_session"]
        new = "another long password"
        fields = {"new_password": new, "confirm_password": new}
        reply = self.post("/settings/password", current_password="wrong", **fields)
        self.assertEqual(reply.status_code, 422)
        reply = self.post("/settings/password", current_password=support.PASSWORD, **fields)
        self.assertEqual(reply.status_code, 303)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertFalse(auth_store.session_valid(other))
        self.assertTrue(auth_store.verify("admin", new))

    def test_redirects_stay_on_this_site(self):
        for value in (
            "https://evil.test",
            "//evil.test",
            "/\t/evil.test",
            "/\\evil.test",
            "javascript:alert(1)",
            "",
            None,
        ):
            self.assertEqual(web.safe_next(value), "/")
        self.assertEqual(web.safe_next("/inventory?q=a b&page=2"), "/inventory?q=a+b&page=2")

    def test_setup(self):
        client = TestClient(main.app, follow_redirects=False)
        self.assertEqual(client.get("/").headers["location"], "/setup")
        self.assertEqual(client.get("/login").headers["location"], "/setup")
        self.assertEqual(client.get("/setup").status_code, 200)
        token = (support.BASE / "config" / "setup-token").read_text().strip()
        self.assertNotIn(token, client.get("/setup").text)
        fields = {
            "setup_token": "wrong",
            "password": "short",
            "confirm_password": "short",
            "plex_url": self.url,
            "library_ids": "1",
            "plex_token": "a",
            "tmdb_token": "b",
        }
        self.assertIn("setup token is not correct", client.post("/setup", data=fields).text)
        fields["setup_token"] = token
        self.assertIn("at least 12", client.post("/setup", data=fields).text)
        fields.update(password=support.PASSWORD, confirm_password=support.PASSWORD)
        reply = client.post("/setup", data=fields)
        self.assertEqual(reply.headers["location"], "/settings?done=setup")
        self.assertEqual(client.get("/settings?done=setup").status_code, 200)
        self.assertEqual(schedule.load()["interval_hours"], 6)
        self.assertEqual(client.get("/setup").status_code, 404)
        self.assertFalse((support.BASE / "config" / "setup-token").exists())

    def test_health_reports_a_broken_database(self):
        client = TestClient(main.app)
        self.assertEqual(client.get("/health").json()["status"], "ok")
        path = support.BASE / "state" / "ripaudit.sqlite3"
        path.write_bytes(b"broken" * 1000)
        self.assertEqual(client.get("/health").status_code, 503)


if __name__ == "__main__":
    unittest.main()
