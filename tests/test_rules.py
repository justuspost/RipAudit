import support  # noqa: F401, I001
import copy
import unittest

import preferences
import rules
import validations

LIMITS = preferences.DEFAULTS["thresholds"]


def judge(actual, expected, **changes):
    known = {"overrides": {}, "matches": {}, "tmdb": {}}
    known.update(changes.pop("known", {}))
    row = {
        "rating_key": "9",
        "version": 1,
        "files": "/data/Example.mkv",
        "status": "MEASURED",
        "actual_minutes": actual,
        "expected_minutes": expected,
        "note": "",
        **changes,
    }
    return rules.apply(row, changes.get("limits", LIMITS), known)


class RuleTests(unittest.TestCase):
    def test_limits(self):
        for actual, expected, status in (
            (48.05, 122, "SHORT_REVIEW"),
            (120, 122, "NO_RUNTIME_ISSUE"),
            (119.9, 122, "SLIGHTLY_SHORT"),
            (117, 122, "SLIGHTLY_SHORT"),
            (116.9, 122, "SHORT_REVIEW"),
            (114.5, 120, "SHORT_REVIEW"),  # passed in 0.2.3
            (19.5, 24, "SHORT_REVIEW"),  # passed in 0.2.3
            (23.2, 24, "NO_RUNTIME_ISSUE"),  # TMDB rounds to a minute
            (117.03, 113, "NO_RUNTIME_ISSUE"),
            (118.1, 113, "LONG_OR_DIFFERENT_CUT"),
            (100, "", "NO_EXPECTED_RUNTIME"),
            (100, 0, "NO_EXPECTED_RUNTIME"),
        ):
            with self.subTest(actual=actual, expected=expected):
                self.assertEqual(judge(actual, expected)["status"], status)

    def test_results_saved_by_the_previous_release_are_judged_again(self):
        self.assertEqual(judge(19.5, 24, status="NO_RUNTIME_ISSUE")["status"], "SHORT_REVIEW")
        row = judge("", 24, status="FILE_CHECK_ERROR", note="RECENT_FILE_DEFERRED")
        self.assertEqual(row["status"], "PENDING")

    def test_changed_limits_apply_without_a_scan(self):
        loose = {**LIMITS, "high_minutes": 30.0, "high_percent": 50.0}
        self.assertEqual(judge(110, 122, limits=loose)["status"], "SLIGHTLY_SHORT")

    def test_disc_runtime_replaces_tmdb(self):
        known = {"overrides": {"/data/Example.mkv": {"minutes": 100.0, "note": "Case"}}}
        row = judge(99.5, 122, known=known)
        self.assertEqual((row["status"], row["expected_source"]), ("NO_RUNTIME_ISSUE", "Disc"))
        self.assertEqual(
            judge(99.5, 122, files="/data/B.mkv", known=known)["status"], "SHORT_REVIEW"
        )

    def test_chosen_match_replaces_the_plex_match(self):
        known = {"matches": {"9": "7"}, "tmdb": {"7": {"minutes": 100, "title": "Right"}}}
        row = judge(99.5, 122, known=known)
        self.assertEqual((row["status"], row["tmdb_id"]), ("NO_RUNTIME_ISSUE", "7"))

    def test_problems_are_not_hidden_by_a_good_runtime(self):
        self.assertEqual(judge(100, 100, probe_warning="x")["status"], "PROBE_WARNING_REVIEW")
        self.assertEqual(judge("", 100, status="FILE_CHECK_ERROR")["status"], "FILE_CHECK_ERROR")

    def test_a_lookup_failure_is_not_called_a_missing_runtime(self):
        self.assertEqual(judge(100, "", status="TMDB_LOOKUP_ERROR")["status"], "TMDB_LOOKUP_ERROR")

    def test_identity_is_unchanged_from_0_2_3(self):
        row = {"rating_key": "42", "version": 1, "file_fingerprint": "/data/Yuma.mkv|100|200"}
        self.assertEqual(
            validations.identity(row),
            "25f5733394285bb7fbb0bc584f7c32f88f74f474398d122c0d7ab890e7de3c49",
        )


class PreferenceTests(unittest.TestCase):
    def test_bad_values_are_refused(self):
        for section, key, value in (
            ("thresholds", "short_minutes", -1),
            ("thresholds", "short_minutes", float("nan")),
            ("thresholds", "high_minutes", 1),
            ("notify", "kind", "email"),
            ("notify", "digest_hour", 24),
        ):
            data = copy.deepcopy(preferences.DEFAULTS)
            data[section][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                preferences.validate(data)

    def test_mappings_stay_inside_the_media_folder(self):
        for target in ("/etc", str(support.MEDIA) + "/../x", str(support.MEDIA) + "2"):
            data = copy.deepcopy(preferences.DEFAULTS)
            data["path_mappings"] = [{"plex": "/movies", "container": target}]
            with self.subTest(target=target), self.assertRaises(ValueError):
                preferences.validate(data)


if __name__ == "__main__":
    unittest.main()
