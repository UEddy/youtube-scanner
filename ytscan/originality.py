"""On-demand originality check for a video idea.

python3 -m ytscan.originality   (inputs come from environment variables)

  IDEA       one line describing the video's angle
  PHRASES    up to 5 search phrases, separated by ;
  KEYWORDS   optional, comma separated words that define the angle

For each phrase it runs two English searches (last 12 months, and all time),
then reads views, dates and channels for the results. Each result is compared
with the idea by plain word overlap, and a verdict line says whether the angle
is already done well, done but weak, or open.

Quota: before any YouTube call it counts this Pacific day's scan and check runs
in this repo (plus the daily scan that is still to come) and refuses to run if
the day's search calls could pass the limit in config/originality.json.

Output is notices on the run page, removed with the run by the 25-day cleanup.
The API key is never printed.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .api import ApiError, QuotaBudgetExceeded, YouTubeClient, http_transport
from .report import _cmd_escape, day, mins, num
from .scan import parse_duration, parse_time

HERE = Path(__file__).resolve().parent.parent
PACIFIC = ZoneInfo("America/Los_Angeles")
NOTICE_LIMIT = 3500


# ---------- quota ledger -----------------------------------------------------

def pacific_day_start(now: datetime) -> datetime:
    """Start of the current YouTube quota day (midnight Pacific), in UTC."""
    local = now.astimezone(PACIFIC)
    start = datetime(local.year, local.month, local.day, tzinfo=PACIFIC)
    return start.astimezone(timezone.utc)


def scan_search_calls(scan_config: dict) -> int:
    """Search calls one daily scan makes: keywords x durations x pages."""
    kws = sum(len(n["keywords"]) for n in scan_config["niches"].values())
    durations = len(scan_config.get("durations", ["medium", "long"]))
    pages = int(scan_config.get("search_pages_per_keyword", 1))
    return min(kws * durations * pages, int(scan_config.get("max_search_calls", 60)), 95)


@dataclass
class Ledger:
    used: int        # search calls already made today (upper bound)
    reserved: int    # held back for the daily scan that hasn't run yet
    this_check: int
    limit: int

    @property
    def total(self) -> int:
        return self.used + self.reserved + self.this_check

    @property
    def ok(self) -> bool:
        return self.total <= self.limit


def ledger(runs: list[dict], now: datetime, scan_calls: int, check_calls: int,
           limit: int, this_run_id: str = "") -> Ledger:
    """Count today's runs. Every run counts at its full search budget, even if
    it failed or was refused, so the estimate can only be too high."""
    start = pacific_day_start(now)
    used = 0
    scheduled_done = False
    for r in runs:
        if str(r.get("id")) == str(this_run_id):
            continue
        if parse_time(r["created_at"]) < start:
            continue
        path = r.get("path", "")
        if path.endswith("/scan.yml"):
            used += scan_calls
            if r.get("event") == "schedule":
                scheduled_done = True
        elif path.endswith("/check.yml"):
            used += check_calls
    return Ledger(used=used, reserved=0 if scheduled_done else scan_calls,
                  this_check=check_calls, limit=limit)


def github_runs(since: datetime) -> list[dict]:
    """This repo's workflow runs created since `since`, via the run's own token."""
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GH_TOKEN"]
    runs: list[dict] = []
    for page in range(1, 6):
        q = urllib.parse.urlencode({"created": f">={since.strftime('%Y-%m-%dT%H:%M:%SZ')}",
                                    "per_page": 100, "page": page})
        req = urllib.request.Request(f"{api}/repos/{repo}/actions/runs?{q}", headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        with urllib.request.urlopen(req, timeout=20) as resp:
            batch = json.loads(resp.read().decode("utf-8")).get("workflow_runs", [])
        runs += batch
        if len(batch) < 100:
            break
    return runs


# ---------- word matching ----------------------------------------------------

STOP = set("""a an and are as at be but by can do does for from has have how i in
into is it its just of on or our so than that the their them then there these
they this to too up us was we what when where which who why will with you your
explained explain explains video""".split())


def stem(word: str) -> str:
    for suffix in ("ing", "ies", "es", "ed", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def words(text: str) -> list[str]:
    return [stem(w) for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP]


def is_english(snippet: dict) -> bool:
    for key in ("defaultAudioLanguage", "defaultLanguage"):
        lang = (snippet.get(key) or "").lower()
        if lang and not lang.startswith("en"):
            return False
    letters = [c for c in snippet.get("title", "") if c.isalpha()]
    if letters and sum(not c.isascii() for c in letters) / len(letters) > 0.3:
        return False
    return True


@dataclass
class Match:
    id: str
    title: str
    channel: str
    published_at: datetime
    views: int | None
    duration_s: int | None
    score: float          # own word overlap with the idea, 0 to 1
    title_words: int      # idea words found in the title
    recent: bool

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"


def score(title: str, description: str, key: set[str], phrases: list[list[str]]) -> tuple[float, int]:
    t = set(words(title))
    d = set(words(description)) - t
    in_title = key & t
    in_desc = key & d
    s = (2 * len(in_title) + len(in_desc)) / (2 * len(key)) if key else 0.0
    if any(p and set(p) <= t for p in phrases):
        s += 0.25
    return min(s, 1.0), len(in_title)


# ---------- the check --------------------------------------------------------

@dataclass
class CheckResult:
    idea: str
    key: list[str]
    matches: list[Match]
    dropped_short: int
    dropped_lang: int
    search_calls: int
    units: int
    warnings: list[str]
    verdict: str


def parse_inputs(idea: str, phrases: str, keywords: str, cfg: dict):
    idea = " ".join(idea.split())[:300]
    plist = [" ".join(p.split())[:100] for p in phrases.split(";") if p.strip()]
    plist = plist[: int(cfg.get("max_phrases", 5))]
    if not idea or not plist:
        raise ValueError("an idea and at least one search phrase are needed")
    if keywords.strip():
        key = {w for k in keywords.split(",") for w in words(k)}
    else:
        key = set(words(idea))
    return idea, plist, key


def run_check(client: YouTubeClient, idea: str, phrases: list[str], key: set[str],
              cfg: dict, now: datetime) -> CheckResult:
    warnings: list[str] = []
    recent_after = (now - timedelta(days=int(cfg.get("recent_days", 365)))
                    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids: list[str] = []
    try:
        for p in phrases:
            for after in (recent_after, None):
                body = client.search_relevance(p, after, cfg.get("region", "US"),
                                               cfg.get("language", "en"),
                                               int(cfg.get("results_per_search", 25)))
                for it in body.get("items", []):
                    vid = it.get("id", {}).get("videoId")
                    if vid and vid not in ids:
                        ids.append(vid)
    except QuotaBudgetExceeded as exc:
        warnings.append(f"Stopped searching early: {exc}")
    except ApiError as exc:
        warnings.append(f"Search failed: {exc}")

    phrase_words = [words(p) for p in phrases]
    min_len = int(cfg.get("min_video_seconds", 240))
    matches: list[Match] = []
    short = lang = 0
    try:
        for item in client.videos(ids):
            sn = item.get("snippet", {})
            dur = parse_duration(item.get("contentDetails", {}).get("duration"))
            if dur is not None and dur < min_len:
                short += 1
                continue
            if not is_english(sn):
                lang += 1
                continue
            s, tw = score(sn.get("title", ""), sn.get("description", ""), key, phrase_words)
            views = item.get("statistics", {}).get("viewCount")
            published = parse_time(sn["publishedAt"])
            matches.append(Match(
                id=item["id"], title=sn.get("title", ""), channel=sn.get("channelTitle", ""),
                published_at=published, views=int(views) if views is not None else None,
                duration_s=dur, score=s, title_words=tw,
                recent=published.strftime("%Y-%m-%dT%H:%M:%SZ") >= recent_after))
    except (QuotaBudgetExceeded, ApiError) as exc:
        warnings.append(f"Video details incomplete: {exc}")

    matches.sort(key=lambda m: (-m.score, -(m.views or 0)))
    return CheckResult(idea=idea, key=sorted(key), matches=matches, dropped_short=short,
                       dropped_lang=lang, search_calls=client.search_calls,
                       units=client.units, warnings=warnings,
                       verdict=verdict(matches, cfg, bool(ids)))


def verdict(matches: list[Match], cfg: dict, searched: bool) -> str:
    if not searched:
        return "No verdict: the searches returned nothing, so this check is incomplete."
    close_at = float(cfg.get("close_match", 0.5))
    strong = int(cfg.get("strong_views", 100000))
    close = [m for m in matches if m.score >= close_at]
    big = [m for m in close if (m.views or 0) >= strong]
    if big:
        best = max(big, key=lambda m: m.views or 0)
        recent = sum(m.recent for m in big)
        return (f"Already done well: {len(big)} close English videos have over "
                f"{num(strong)} views ({recent} of them from the last 12 months). "
                f"Biggest: \"{best.title[:80]}\" by {best.channel}, {num(best.views)} views.")
    if close:
        return (f"Done but weak: {len(close)} close English videos, none over "
                f"{num(strong)} views.")
    return "Open: no close match among the English long-form results."


# ---------- output ------------------------------------------------------------

def _clip(text: str) -> str:
    if len(text) > NOTICE_LIMIT:
        text = text[: NOTICE_LIMIT - 20].rsplit("\n", 1)[0] + "\n(cut for length)"
    return text


def notices(r: CheckResult, led: Ledger | None) -> list[tuple[str, str]]:
    head = [f"Idea: {r.idea}",
            f"Verdict: {r.verdict}",
            f"Idea words: {', '.join(r.key)}",
            f"{len(r.matches)} English long-form videos compared; dropped "
            f"{r.dropped_short} Shorts and {r.dropped_lang} non-English.",
            f"Quota: {r.search_calls} search calls, {r.units} units."]
    if led:
        head.append(f"Search calls today including this check: at most {led.total} "
                    f"of {led.limit} allowed.")
    head += [f"Warning: {w}" for w in r.warnings]
    head.append("Match % is this tool's own word overlap with the idea, not YouTube data.")
    rows = [f"- {round(m.score * 100)}% | {m.title[:80]} | {m.channel} | "
            f"views {num(m.views)} | {day(m.published_at)} | {mins(m.duration_s)} | {m.id}"
            for m in r.matches[:15]]
    return [("Originality check", _clip("\n".join(head))),
            ("Closest videos", _clip("\n".join(rows) or "None."))]


def emit(title: str, message: str, kind: str = "notice") -> None:
    print(f"::{kind} title={_cmd_escape(title, True)}::{_cmd_escape(message)}")


def main() -> int:
    cfg = json.loads((HERE / "config" / "originality.json").read_text(encoding="utf-8"))
    scan_cfg = json.loads((HERE / "config" / "niches.json").read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    try:
        idea, phrases, key = parse_inputs(os.environ.get("IDEA", ""),
                                          os.environ.get("PHRASES", ""),
                                          os.environ.get("KEYWORDS", ""), cfg)
    except ValueError as exc:
        emit("Originality check refused", str(exc), "error")
        return 2

    check_calls = min(int(cfg.get("search_calls_per_check", 10)), 2 * len(phrases))
    led = ledger(github_runs(pacific_day_start(now)), now, scan_search_calls(scan_cfg),
                 int(cfg.get("search_calls_per_check", 10)), int(cfg.get("refuse_above", 90)),
                 os.environ.get("GITHUB_RUN_ID", ""))
    if not led.ok:
        emit("Originality check refused",
             f"Today's search calls could reach {led.total} with this check "
             f"({led.used} used, {led.reserved} held for the daily scan), over the "
             f"{led.limit} limit. Try again after midnight Pacific time.", "error")
        return 3

    try:
        transport = http_transport(os.environ.get("YOUTUBE_API_KEY", ""))
    except ValueError as exc:
        emit("Originality check failed", str(exc), "error")
        return 2
    client = YouTubeClient(transport, max_search_calls=check_calls, max_units=200)
    result = run_check(client, idea, phrases, key, cfg, now)

    out = notices(result, led)
    for title, message in out:
        emit(title, message)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            for title, message in out:
                safe = message.replace("```", "'''")
                f.write(f"## {title}\n\n```\n{safe}\n```\n\n")
    print(f"Done: {len(result.matches)} videos compared, {result.search_calls} search calls.")
    return 0 if result.matches or not result.warnings else 1


if __name__ == "__main__":
    sys.exit(main())
