"""Offline tests: a fake YouTube API stands in for the real one, so no key
or quota is needed. Run with: python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import csv
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ytscan import api, derived, report  # noqa: E402
from ytscan.api import QuotaBudgetExceeded, YouTubeClient  # noqa: E402
from ytscan.scan import run_scan  # noqa: E402

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
CONFIG = json.loads((ROOT / "config" / "niches.json").read_text())
RPM = json.loads((ROOT / "config" / "rpm_ranges.json").read_text())


def _video(vid, ch, title, published, views, duration="PT18M3S", ch_title=None):
    return {"id": vid, "snippet": {"title": title, "channelId": ch,
                                   "channelTitle": ch_title or ch, "publishedAt": published},
            "statistics": {"viewCount": str(views), "likeCount": "10", "commentCount": "2"},
            "contentDetails": {"duration": duration}}


# Finance Stack style: old account, first upload 31 Oct, 4 uploads total.
FS_UPLOADS = [
    _video("fs1", "UCfs", "How the Fed broke the economy", "2026-10-31T10:00:00Z", 40_000),
    _video("fs2", "UCfs", "Why your rent keeps rising", "2026-11-10T10:00:00Z", 60_000),
    _video("fs3", "UCfs", "The 2026 economy explained", "2026-11-20T10:00:00Z", 1_500_000),
    _video("fs4", "UCfs", "Inflation in 20 minutes", "2026-12-01T10:00:00Z", 50_000),
]
UB_UPLOADS = [
    _video("ub1", "UCub", "<script>alert(1)</script> AI explained", "2026-10-01T10:00:00Z", 900_000),
    _video("ub2", "UCub", "=HYPERLINK(\"http://evil\") how ai works", "2026-10-15T10:00:00Z", 100_000),
    _video("ub3", "UCub", "AI agents explained", "2026-11-01T10:00:00Z", 120_000),
    _video("ub4", "UCub", "What is an LLM", "2026-11-15T10:00:00Z", 80_000),
]
OLD_HIT = _video("old1", "UCold", "Economy explained (again)", "2026-11-25T10:00:00Z", 3_000_000)
SHORT = _video("sh1", "UCsh", "economy in 40 seconds", "2026-12-01T10:00:00Z", 9_000_000, "PT40S")
ALL_VIDEOS = {v["id"]: v for v in FS_UPLOADS + UB_UPLOADS + [OLD_HIT, SHORT]}

CHANNELS = {
    "UCfs": {"id": "UCfs", "snippet": {"title": "Finance Stack", "customUrl": "@financestack",
                                       "publishedAt": "2019-03-01T00:00:00Z", "country": "GB"},
             "statistics": {"viewCount": "1650000", "subscriberCount": "21200", "videoCount": "4",
                            "hiddenSubscriberCount": False},
             "contentDetails": {"relatedPlaylists": {"uploads": "UUfs"}}},
    "UCub": {"id": "UCub", "snippet": {"title": "Undocumented Behavior", "customUrl": "@undoc",
                                       "publishedAt": "2026-09-28T00:00:00Z"},
             "statistics": {"viewCount": "1200000", "hiddenSubscriberCount": True, "videoCount": "4"},
             "contentDetails": {"relatedPlaylists": {"uploads": "UUub"}}},
    "UCold": {"id": "UCold", "snippet": {"title": "Big Old Econ", "publishedAt": "2014-01-01T00:00:00Z"},
              "statistics": {"viewCount": "900000000", "subscriberCount": "3000000",
                             "videoCount": "900", "hiddenSubscriberCount": False},
              "contentDetails": {"relatedPlaylists": {"uploads": "UUold"}}},
    "UCsh": {"id": "UCsh", "snippet": {"title": "Shorts Farm", "publishedAt": "2026-11-01T00:00:00Z"},
             "statistics": {"viewCount": "50000000", "subscriberCount": "100000", "videoCount": "300",
                            "hiddenSubscriberCount": False},
             "contentDetails": {"relatedPlaylists": {"uploads": "UUsh"}}},
}
PLAYLISTS = {"UUfs": FS_UPLOADS, "UUub": UB_UPLOADS}


class FakeYouTube:
    def __init__(self):
        self.calls = []

    def __call__(self, endpoint, params):
        self.calls.append((endpoint, dict(params)))
        if endpoint == "search":
            q = params["q"]
            if "economy" in q or "stock" in q or "federal" in q:
                ids = ["fs3", "old1", "sh1"]
            elif "ai" in q or "tech" in q:
                ids = ["ub1", "ub2"]
            else:
                ids = []
            return {"items": [{"id": {"kind": "youtube#video", "videoId": i}} for i in ids]}
        if endpoint == "videos":
            return {"items": [ALL_VIDEOS[i] for i in params["id"].split(",") if i in ALL_VIDEOS]}
        if endpoint == "channels":
            return {"items": [CHANNELS[i] for i in params["id"].split(",") if i in CHANNELS]}
        if endpoint == "playlistItems":
            vids = PLAYLISTS.get(params["playlistId"], [])
            return {"items": [{"contentDetails": {"videoId": v["id"],
                                                  "videoPublishedAt": v["snippet"]["publishedAt"]}}
                              for v in vids]}
        raise AssertionError(endpoint)


def scan(max_search=60):
    fake = FakeYouTube()
    client = YouTubeClient(fake, max_search_calls=max_search, max_units=3000)
    return run_scan(client, CONFIG, now=NOW), fake


class ScanTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("DERIVED_METRICS_ACCEPTED", None)

    def test_finds_new_channels_including_old_account_with_new_uploads(self):
        result, _ = scan()
        by = {c.title: c for c in result.channels}
        self.assertTrue(by["Finance Stack"].is_new)          # first upload 31 Oct
        self.assertEqual(by["Finance Stack"].first_upload_at.date().isoformat(), "2026-10-31")
        self.assertTrue(by["Undocumented Behavior"].is_new)  # created 28 Sep
        self.assertIsNone(by["Undocumented Behavior"].subscribers)  # hidden
        self.assertFalse(by["Big Old Econ"].is_new)

    def test_shorts_are_dropped(self):
        result, _ = scan()
        self.assertNotIn("sh1", [v.id for v in result.videos])
        self.assertNotIn("Shorts Farm", [c.title for c in result.channels])

    def test_quota_use_and_search_budget(self):
        result, fake = scan()
        searches = [c for c in fake.calls if c[0] == "search"]
        kws = sum(len(n["keywords"]) for n in CONFIG["niches"].values())
        self.assertEqual(len(searches), kws * len(CONFIG["durations"]))
        self.assertLessEqual(result.search_calls, 100)
        self.assertLess(result.units, 50)
        for _, params in searches:
            self.assertEqual(params["type"], "video")
            self.assertIn(params["videoDuration"], ("medium", "long"))
        result, _ = scan(max_search=5)
        self.assertEqual(result.search_calls, 5)
        self.assertTrue(any("search budget" in w for w in result.warnings))

    def test_raw_mode_has_no_derived_metrics(self):
        result, _ = scan()
        md = report.markdown(result, RPM)
        self.assertNotIn("Est. month", md)
        self.assertNotIn("vs channel median", md)
        self.assertIn("Finance Stack", md)

    def test_derived_mode_when_accepted(self):
        result, _ = scan()
        with mock.patch.dict(os.environ, {"DERIVED_METRICS_ACCEPTED": "yes"}):
            md = report.markdown(result, RPM)
            self.assertIn("Est. month", md)
            self.assertIn("Not YouTube data and not approved by Google", md)
            fs = next(c for c in result.channels if c.title == "Finance Stack")
            hit = next(v for v in fs.hits if v.id == "fs3")
            # median of 40k, 60k, 50k is 50k, so 1.5M is 30x
            self.assertAlmostEqual(derived.outlier_ratio(hit, fs), 30.0)
            est = derived.channel_estimate(fs, NOW, CONFIG, RPM)
            self.assertEqual(est.rpm_niche, "finance")
            self.assertEqual(est.days_live, 42)
            self.assertLess(est.est_month_low, est.est_month_high)

    def test_outputs_are_escaped(self):
        result, _ = scan()
        page = report.html_page(result, RPM)
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)
        with tempfile.TemporaryDirectory() as d:
            report.write_all(result, RPM, Path(d))
            with open(Path(d) / "videos.csv", encoding="utf-8", newline="") as f:
                rows = list(csv.reader(f))
            titles = [r[2] for r in rows[1:]]
            self.assertTrue(all(not t.startswith("=") for t in titles))
            self.assertTrue(any(t.startswith("'=HYPERLINK") for t in titles))
            for name in ("summary.md", "report.html", "channels.csv", "videos.csv"):
                self.assertTrue((Path(d) / name).exists())


    def test_english_flag(self):
        from ytscan.scan import is_english
        self.assertTrue(is_english({"title": "Why the economy feels broken"}))
        self.assertFalse(is_english({"title": "गैस की कीमतें और महंगाई"}))
        self.assertFalse(is_english({"title": "Economy", "defaultAudioLanguage": "hi"}))
        self.assertTrue(is_english({"title": "Economy", "defaultAudioLanguage": "en-US"}))

    def test_run_notices_are_single_line_and_raw(self):
        result, _ = scan()
        cmds = report.notice_commands(result)
        self.assertEqual(len(cmds), min(10, 1 + 2 * len(CONFIG["niches"])))
        for c in cmds:
            self.assertTrue(c.startswith("::notice title="))
            self.assertNotIn("\n", c)
            self.assertNotIn("\r", c)
            self.assertNotIn("Est.", c)
        joined = " ".join(m for _, m in report.notices(result))
        self.assertIn("English / other", joined)
        self.assertNotIn("median", joined.lower())
        self.assertIn("Finance Stack", joined)
        self.assertNotIn("AIza", joined)


class TransportTests(unittest.TestCase):
    KEY = "AIzaFAKEKEYFORTESTS000000000000000000"

    def test_key_never_appears_in_errors(self):
        err = urllib.error.HTTPError(
            f"https://www.googleapis.com/youtube/v3/search?key={self.KEY}", 403, "Forbidden", {},
            io.BytesIO(b'{"error":{"errors":[{"reason":"quotaExceeded"}]}}'))
        with mock.patch("urllib.request.urlopen", side_effect=err):
            call = api.http_transport(self.KEY)
            with self.assertRaises(api.ApiError) as ctx:
                call("search", {"q": "x"})
        self.assertIn("quotaExceeded", str(ctx.exception))
        self.assertNotIn(self.KEY, str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)

    def test_rejects_missing_key(self):
        with self.assertRaises(ValueError):
            api.http_transport("")

    def test_budget_guard(self):
        client = YouTubeClient(lambda e, p: {"items": []}, max_search_calls=1, max_units=1)
        client.search_videos("a", "2026-01-01T00:00:00Z", "long", "US", "en")
        with self.assertRaises(QuotaBudgetExceeded):
            client.search_videos("b", "2026-01-01T00:00:00Z", "long", "US", "en")


if __name__ == "__main__":
    unittest.main()
