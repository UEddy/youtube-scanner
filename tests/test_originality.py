"""Offline tests for the originality check (no network, fake key)."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ytscan import originality as o  # noqa: E402
from ytscan.api import YouTubeClient  # noqa: E402

CFG = {"region": "US", "language": "en", "max_phrases": 5, "results_per_search": 25,
       "recent_days": 365, "min_video_seconds": 240, "close_match": 0.5,
       "strong_views": 100000, "search_calls_per_check": 10, "refuse_above": 90}
NOW = datetime(2026, 12, 12, 18, 30, tzinfo=timezone.utc)


def run(i, path, created, event="workflow_dispatch"):
    return {"id": i, "path": f".github/workflows/{path}", "created_at": created, "event": event}


class LedgerTests(unittest.TestCase):
    def test_pacific_day_start(self):
        self.assertEqual(o.pacific_day_start(NOW).isoformat(), "2026-12-12T08:00:00+00:00")
        summer = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)  # 20:00 PDT on 30 Jun
        self.assertEqual(o.pacific_day_start(summer).isoformat(), "2026-06-30T07:00:00+00:00")

    def test_today_counts_scans_and_reserves_daily_scan(self):
        runs = [run(1, "scan.yml", "2026-12-12T16:17:13Z"),
                run(2, "scan.yml", "2026-12-12T16:28:54Z"),
                run(3, "scan.yml", "2026-12-12T06:17:00Z", "schedule"),  # yesterday's PT day
                run(9, "check.yml", "2026-12-12T18:29:00Z")]               # this run
        led = o.ledger(runs, NOW, 22, 10, 90, "9")
        self.assertEqual((led.used, led.reserved, led.this_check), (44, 22, 10))
        self.assertTrue(led.ok)

    def test_refuses_when_over_limit(self):
        runs = [run(i, "check.yml", "2026-12-12T17:00:00Z") for i in range(1, 6)]
        runs += [run(10, "scan.yml", "2026-12-12T16:17:13Z")]
        led = o.ledger(runs, NOW, 22, 10, 90)
        self.assertEqual(led.total, 50 + 22 + 22 + 10)
        self.assertFalse(led.ok)

    def test_no_reserve_once_scheduled_scan_ran(self):
        later = datetime(2026, 12, 13, 7, 0, tzinfo=timezone.utc)
        runs = [run(1, "scan.yml", "2026-12-13T06:20:00Z", "schedule")]
        self.assertEqual(o.ledger(runs, later, 22, 10, 90).reserved, 0)


def item(vid, title, views, published, dur="PT12M", desc="", lang=None):
    sn = {"title": title, "channelTitle": "Ch " + vid, "publishedAt": published,
          "description": desc}
    if lang:
        sn["defaultAudioLanguage"] = lang
    return {"id": vid, "snippet": sn, "statistics": {"viewCount": str(views)},
            "contentDetails": {"duration": dur}}


class FakeYT:
    def __init__(self, items):
        self.items = {i["id"]: i for i in items}
        self.calls = []

    def __call__(self, endpoint, params):
        self.calls.append((endpoint, dict(params)))
        if endpoint == "search":
            return {"items": [{"id": {"videoId": v}} for v in self.items]}
        if endpoint == "videos":
            return {"items": [self.items[v] for v in params["id"].split(",")]}
        raise AssertionError(endpoint)


IDEA = "Gas is up 22 percent: energy explains the gap between raises and inflation"
PHRASES = "why gas prices went up; wages vs inflation gap"
KEYWORDS = "gas, energy, inflation, raise, wage, gap"


class CheckTests(unittest.TestCase):
    def check(self, items):
        idea, phrases, key = o.parse_inputs(IDEA, PHRASES, KEYWORDS, CFG)
        fake = FakeYT(items)
        client = YouTubeClient(fake, max_search_calls=10, max_units=200)
        return o.run_check(client, idea, phrases, key, CFG, NOW), fake

    def test_searches_both_windows_in_english(self):
        r, fake = self.check([item("a", "Why gas prices went up", 5000, "2026-06-01T00:00:00Z")])
        searches = [p for e, p in fake.calls if e == "search"]
        self.assertEqual(len(searches), 4)
        self.assertEqual(sum("publishedAfter" in p for p in searches), 2)
        self.assertTrue(all(p["relevanceLanguage"] == "en" for p in searches))
        self.assertEqual(r.search_calls, 4)

    def test_verdicts_and_filters(self):
        items = [
            item("big", "Why your raise can't beat inflation: the energy and gas gap",
                 2_000_000, "2026-03-01T00:00:00Z"),
            item("weak", "Wages vs inflation gap", 4000, "2025-01-01T00:00:00Z"),
            item("off", "Best pizza in New York", 9_000_000, "2026-05-01T00:00:00Z"),
            item("short", "Gas prices inflation energy", 50000, "2026-05-01T00:00:00Z", "PT45S"),
            item("hi", "गैस की कीमतें और महंगाई", 900000, "2026-05-01T00:00:00Z"),
            item("es", "Gas inflation energy wage gap", 900000, "2026-05-01T00:00:00Z", lang="es"),
        ]
        r, _ = self.check(items)
        self.assertEqual([m.id for m in r.matches][:2], ["big", "weak"])
        self.assertEqual((r.dropped_short, r.dropped_lang), (1, 2))
        self.assertTrue(r.verdict.startswith("Already done well"))
        r2, _ = self.check(items[1:3])
        self.assertTrue(r2.verdict.startswith("Done but weak"))
        r3, _ = self.check(items[2:3])
        self.assertTrue(r3.verdict.startswith("Open"))

    def test_notices_are_single_line_and_keyless(self):
        evil = item("x", "Gas inflation\n::error::injected %0A", 10, "2026-01-01T00:00:00Z")
        r, _ = self.check([evil])
        for title, msg in o.notices(r, None):
            line = f"::notice title={o._cmd_escape(title, True)}::{o._cmd_escape(msg)}"
            self.assertNotIn("\n", line)
            self.assertNotIn("AIza", line)

    def test_input_limits(self):
        idea, phrases, _ = o.parse_inputs("x " * 400, ";".join(["p"] * 9), "", CFG)
        self.assertLessEqual(len(idea), 300)
        self.assertEqual(len(phrases), 5)
        with self.assertRaises(ValueError):
            o.parse_inputs("", "", "", CFG)


if __name__ == "__main__":
    unittest.main()
