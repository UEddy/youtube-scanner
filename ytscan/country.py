"""One-off check: do new channels listing different countries get shown alike?

Samples videos by upload time, never by views, so videos nobody watched are
included. Prints one short row per new channel as run notices. The stats leave
with the run. Ratios are not computed here.

python3 -m ytscan.country fetch     (needs YOUTUBE_API_KEY)
python3 -m ytscan.country show N    (prints part N of the rows)
"""

from __future__ import annotations

import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .api import ApiError, QuotaBudgetExceeded, YouTubeClient, http_transport
from .originality import emit
from .scan import _channel_from_item, _video_from_item

OUT = Path("out/rows.txt")
NEW_DAYS = 120
MIN_AGE_DAYS = 6
CHUNK = 3400
PER_STEP = 10
KEYWORDS = """could you become a billionaire
what if you had money
would you rather money
what if you animated
how to get rich animated
money explained animated
explained like you're 5 money
billionaire explained
personal finance
psychology of money
stickman money
wojak finance
POV you became rich
paycheck to paycheck
cost of living
why everything is expensive
economy explained
how companies make money
rise and fall of company
rich vs poor mindset
credit card debt
save money tips
passive income
investing for beginners
levels of wealth
millionaire story
why you are broke
stock market explained""".splitlines()


def iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def searches(now: datetime):
    """Two cut-off times per keyword. Hours rotate through the day so no
    country's posting hours are favoured."""
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for i, kw in enumerate(KEYWORDS):
        for back in (7, 18):
            yield kw, base - timedelta(days=back, hours=(i * 5 + back) % 24)


def fetch() -> int:
    now = datetime.now(timezone.utc)
    budget = int(os.environ.get("SEARCH_CALLS", "56"))
    client = YouTubeClient(http_transport(os.environ.get("YOUTUBE_API_KEY", "")),
                           max_search_calls=budget, max_units=600)
    ids: list[str] = []
    notes: list[str] = []
    try:
        for kw, before in searches(now):
            body = client._get("search", {
                "part": "snippet", "type": "video", "q": kw, "order": "date",
                "publishedAfter": iso(now - timedelta(days=38)),
                "publishedBefore": iso(before), "videoDuration": "medium",
                "regionCode": "US", "relevanceLanguage": "en", "maxResults": 50})
            ids += [i["id"]["videoId"] for i in body.get("items", [])
                    if i.get("id", {}).get("videoId")]
    except (QuotaBudgetExceeded, ApiError) as exc:
        notes.append(f"searching stopped: {exc}")

    vids = [_video_from_item(i) for i in client.videos(ids)]
    vids = [v for v in vids if v.english and v.views is not None
            and now - v.published_at >= timedelta(days=MIN_AGE_DAYS)]
    chans = {}
    for item in client.channels({v.channel_id for v in vids}):
        c = _channel_from_item(item)
        chans[c.id] = c
    hits = defaultdict(list)
    for v in vids:
        if v.channel_id in chans:
            hits[v.channel_id].append(v)

    rows, old = [], defaultdict(Counter)
    for cid, vs in hits.items():
        c = chans[cid]
        best = max(vs, key=lambda v: v.views)
        cc = c.country or "--"
        if now - c.created_at > timedelta(days=NEW_DAYS):
            o = old[cc]
            o["n"] += 1
            o["1k"] += best.views >= 1000
            o["10k"] += best.views >= 10000
            continue
        pick = min(vs, key=lambda v: v.id)  # one video chosen without looking at views
        rows.append("|".join(str(x).replace("|", "/").replace("\n", " ") for x in (
            cc, c.created_at.strftime("%y%m%d"),
            "?" if c.subscribers is None else c.subscribers, c.video_count, c.views,
            best.views, pick.views, len(vs), best.published_at.strftime("%m%d"),
            (best.duration_s or 0) // 60, c.handle or c.id, best.title[:46])))
    rows.sort()
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text("\n".join(rows), encoding="utf-8")
    emit("Country check totals", "\n".join(
        [f"searches {client.search_calls}, units {client.units}, video ids {len(set(ids))}, "
         f"English and old enough {len(vids)}, channels {len(hits)}, new channels {len(rows)}"]
        + notes + ["older channels, country: n / 1K+ / 10K+"]
        + [f"{k} {o['n']}/{o['1k']}/{o['10k']}"
           for k, o in sorted(old.items(), key=lambda kv: -kv[1]['n'])]))
    return 0 if rows else 1


def parts() -> list[str]:
    out, cur = [], ""
    for line in OUT.read_text(encoding="utf-8").splitlines():
        if len((cur + line).encode()) + 1 > CHUNK:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    return out + [cur] if cur else out


def show(step: int) -> int:
    ps = parts()
    for i in range(step * PER_STEP, min((step + 1) * PER_STEP, len(ps))):
        emit(f"rows {i + 1:02d} of {len(ps)}", ps[i])
    return 0


if __name__ == "__main__":
    sys.exit(fetch() if sys.argv[1] == "fetch" else show(int(sys.argv[2])))
