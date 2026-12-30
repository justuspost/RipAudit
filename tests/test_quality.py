import support  # noqa: I001
import copy
import json
import os
import unittest

import engine
import inventory
import job_store
import mock_services
import quality

UHD = {
    "width": 3840,
    "height": 1600,
    "codec": "hevc",
    "hdr": "HDR10",
    "video_rate": 60_000_000,
    "total_rate": 70_000_000,
    "audio": {"rank": [1, 8, 1], "label": "TrueHD Atmos 7.1"},
}
HD = {
    "width": 1920,
    "height": 800,
    "codec": "h264",
    "hdr": "",
    "video_rate": 30_000_000,
    "total_rate": 35_000_000,
    "audio": {"rank": [1, 6, 0], "label": "DTS-HD MA 5.1"},
}


def version(facts, path, **changes):
    return {
        "identity": path,
        "rating_key": "1",
        "tmdb_id": "9",
        "title": "Movie",
        "edition": "",
        "files": path,
        "file_fingerprint": f"{path}|{len(path)}|1",
        "status": "NO_RUNTIME_ISSUE",
        "validated": False,
        "actual_minutes": 100.0,
        "audio": ["eng"],
        "subtitles": ["eng"],
        "quality": facts,
        **changes,
    }


class QualityTests(unittest.TestCase):
    def better(self, one, two, reason):
        self.assertEqual(quality.compare(one, two), (1, reason))
        self.assertEqual(quality.compare(two, one), (-1, reason))

    def test_order(self):
        self.better(UHD, HD, "a higher resolution")
        self.better({**HD, "hdr": "HDR10"}, {**HD, "video_rate": 90_000_000}, "an HDR picture")
        self.better(HD, {**HD, "video_rate": 8_000_000}, "a less compressed picture")
        self.better({**UHD, "hdr": "Dolby Vision"}, UHD, "Dolby Vision")
        self.better(HD, {**HD, "audio": {"rank": [0, 6, 0]}}, "a better audio track")
        self.assertEqual(quality.compare(HD, dict(HD, video_rate=31_000_000)), (0, ""))

    def test_a_newer_codec_needs_fewer_bits(self):
        hevc = {**HD, "codec": "hevc", "video_rate": 19_000_000}
        self.assertEqual(quality.compare(hevc, HD)[0], 0)
        old = {**HD, "codec": "mpeg2video", "video_rate": 34_000_000}
        self.better(HD, old, "a less compressed picture")

    def test_bitrates_are_only_compared_on_the_same_basis(self):
        unknown = {**HD, "video_rate": 0}
        self.assertEqual(quality.compare(HD, unknown), (0, ""))
        self.assertEqual(quality.compare(HD, {**unknown, "total_rate": 0}), (0, ""))

    def test_cropped_and_old_formats(self):
        for size, lines in (
            ((3840, 1600), 2160),
            ((2880, 2160), 2160),
            ((1920, 800), 1080),
            ((1440, 1080), 1080),
            ((1280, 534), 720),
            ((720, 576), 576),
            ((720, 480), 480),
        ):
            self.assertEqual(quality.tier(*size), lines, size)

    def test_reading_streams(self):
        video = {
            "codec_name": "hevc",
            "width": 3840,
            "height": 2160,
            "color_transfer": "smpte2084",
            "tags": {"BPS-eng": "50000000"},
            "side_data_list": [{"side_data_type": "DOVI configuration record"}],
        }
        sound = [
            {"codec_type": "audio", "codec_name": "ac3", "channels": 6},
            {"codec_type": "audio", "codec_name": "dts", "profile": "DTS-HD MA", "channels": 8},
        ]
        facts = quality.read([video, *sound], video, {"bit_rate": "60000000"})
        self.assertEqual(quality.describe(facts), "2160p Dolby Vision HEVC")
        self.assertEqual(facts["video_rate"], 50_000_000)
        self.assertEqual(facts["audio"], {"rank": [1, 8, 0], "label": "DTS-HD MA 7.1"})
        self.assertEqual(quality.describe(quality.read([], {}, {})), "")

    def test_the_lower_version_is_named(self):
        low, high = version(HD, "/a"), version(UHD, "/b")
        result = quality.judge([low, high])
        self.assertEqual((result["verdict"], result["cautions"]), ("remove", []))
        self.assertIs(result["best"], high)
        self.assertEqual(result["lower"], [(low, "a higher resolution")])

    def test_removal_is_not_suggested_when_something_may_be_lost(self):
        for changes, words in (
            ({"status": "SHORT_REVIEW"}, "may be an incomplete rip"),
            ({"status": "PROBE_WARNING_REVIEW"}, "had a problem"),
            ({"edition": "Extended"}, "different editions"),
            ({"title": "Other"}, "different titles"),
            ({"actual_minutes": 94.0}, "differ by 6 minutes"),
            ({"files": "/b.3D.mkv"}, "3D"),
            ({"audio": []}, "audio in eng"),
            ({"subtitles": []}, "subtitles in eng"),
            ({"quality": {**UHD, "video_rate": 9_000_000}}, "more compressed"),
        ):
            with self.subTest(changes=changes):
                result = quality.judge([version(HD, "/a"), {**version(UHD, "/b"), **changes}])
                self.assertEqual(result["verdict"], "check")
                self.assertEqual(result["best"]["identity"], "/b")
                self.assertIn(words, " ".join(result["cautions"]))

    def test_a_checked_short_file_is_trusted(self):
        best = version(UHD, "/b", status="SHORT_REVIEW", validated=True)
        self.assertEqual(quality.judge([version(HD, "/a"), best])["verdict"], "remove")

    def test_equal_and_unread_versions_have_no_winner(self):
        same = quality.judge([version(HD, "/a"), version(HD, "/bb")])
        self.assertEqual((same["verdict"], same["best"], same["cautions"]), ("same", None, []))
        twin = version(HD, "/c", file_fingerprint="/c|2|1")
        self.assertIn(
            "one file seen twice", quality.judge([version(HD, "/a"), twin])["cautions"][0]
        )
        old = version(None, "/a")
        self.assertEqual(quality.judge([old, version(HD, "/b")])["verdict"], "unknown")

    def test_grouping(self):
        rows = [
            version(HD, "/a"),
            version(UHD, "/b", rating_key="2"),  # another library
            version(HD, "/a", rating_key="3"),  # the same file listed twice
            version(HD, "/c", rating_key="4", tmdb_id="8"),
            version(HD, "/d", rating_key="5", tmdb_id=""),
            version(HD, "/e", rating_key="", tmdb_id=""),
            version(HD, "/f", rating_key="2", tmdb_id=""),
        ]
        groups = [[row["files"] for row in group] for group in quality.group(rows)]
        self.assertEqual(groups, [["/a", "/b", "/f"]])


class DuplicatePageTests(support.AppCase):
    media = True

    def setUp(self):
        super().setUp()
        self.open()

    def add_better(self, minutes=95.8):
        target = mock_services.write_better(support.MEDIA, minutes)
        os.utime(target, (1000, 1000))
        self.services.versions["Northbound"] = target.name

    def test_no_duplicates(self):
        self.assertIn("No full scan", self.client.get("/duplicates").text)
        self.scan()
        self.assertIn("No movies with extra versions", self.client.get("/duplicates").text)
        self.assertNotIn("versions</a>", self.client.get("/inventory").text)

    def test_real_files(self):
        self.add_better()
        self.scan()
        text = self.client.get("/duplicates").text
        # The older file has English subtitles that the better one lacks.
        self.assertIn("Check before removing anything", text)
        self.assertIn("subtitles in eng", text)
        self.assertLess(text.index("Highest quality"), text.index("Lower quality<"))
        self.assertIn("2160p HDR10 MPEG-4", text)
        self.assertIn("FLAC 5.1", text)
        self.assertIn("50.0 Mbps", text)
        self.assertIn("The best has a higher resolution", text)
        self.assertEqual(self.client.get("/inventory").text.count("2 versions</a>"), 2)
        exported = self.client.get("/inventory.json?q=2160p").json()["results"]
        self.assertEqual(exported[0]["quality"], "2160p HDR10 MPEG-4")
        self.assertGreater(exported[0]["bytes"], 0)

    def test_keep_all_versions(self):
        self.add_better()
        self.scan()
        item = quality.judge(quality.group(inventory.load()[1])[0])
        self.post("/duplicates/keep", signature=item["signature"], keep="1")
        self.assertNotIn("Northbound (2019)", self.client.get("/duplicates").text)
        self.assertIn("Northbound (2019)", self.client.get("/duplicates?show_kept=1").text)
        self.post("/duplicates/keep", signature=item["signature"], keep="0")
        self.assertIn("Northbound (2019)", self.client.get("/duplicates").text)
        self.assertEqual(self.post("/duplicates/keep", signature="x", keep="1").status_code, 404)

    def test_measurements_from_older_releases_are_read_once_more(self):
        self.add_better()
        self.scan()
        with job_store.connect() as db:
            for table, key in (("probe_cache", "path"), ("results", "id")):
                for row in db.execute(f"SELECT {key}, payload FROM {table}").fetchall():  # noqa: S608
                    saved = copy.copy(json.loads(row["payload"]))
                    saved.pop("quality", None)
                    db.execute(
                        f"UPDATE {table} SET payload=? WHERE {key}=?",  # noqa: S608
                        (json.dumps(saved), row[key]),
                    )
        text = self.client.get("/duplicates").text
        self.assertIn("Run a full scan", text)
        self.assertFalse(
            engine.probe(str(support.MEDIA / "movies" / mock_services.BETTER[1]))["reused"]
        )
        self.scan()
        self.assertIn("Highest quality", self.client.get("/duplicates").text)


if __name__ == "__main__":
    unittest.main()
