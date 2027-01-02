"""One-off check: how long did each channel wait between joining and its first
public video, and how did that first video do?

Reads channel handles from HANDLES (spaces between them). Prints one short row
per channel as run notices, in the order given. No search calls. The stats
leave with the run.

python3 -m ytscan.firstpost fetch   (needs YOUTUBE_API_KEY)
python3 -m ytscan.firstpost show N
"""

from __future__ import annotations

import os
import sys

from . import country
from .api import ApiError, QuotaBudgetExceeded, YouTubeClient, http_transport
from .originality import emit

MAX_PAGES = 8  # 400 videos; past that the true first post is marked unknown


def first_post(client, playlist: str):
    """(oldest public publish time, its id, public videos seen, reached the end)"""
    seen, token = [], None
    for _ in range(MAX_PAGES):
        params = {"part": "contentDetails", "playlistId": playlist, "maxResults": 50}
        if token:
            params["pageToken"] = token
        body = client._get("playlistItems", params)
        for i in body.get("items", []):
            d = i.get("contentDetails", {})
            if d.get("videoPublishedAt"):
                seen.append((d["videoPublishedAt"], d["videoId"]))
        token = body.get("nextPageToken")
        if not token:
            break
    if not seen:
        return None
    at, vid = min(seen)
    return at, vid, len(seen), token is None


def fetch() -> int:
    client = YouTubeClient(http_transport(os.environ.get("YOUTUBE_API_KEY", "")),
                           max_search_calls=0, max_units=4500)
    rows, firsts, notes = [], {}, []
    for n, handle in enumerate(os.environ.get("HANDLES", "").split()):
        key = "forHandle" if handle.startswith("@") else "id"
        try:
            items = client._get("channels", {
                "part": "snippet,contentDetails", key: handle}).get("items", [])
            if not items:
                rows.append([n, "gone"])
                continue
            joined = items[0]["snippet"]["publishedAt"]
            post = first_post(client, items[0]["contentDetails"]["relatedPlaylists"]["uploads"])
        except QuotaBudgetExceeded as exc:
            notes.append(f"stopped at {n}: {exc}")
            break
        except ApiError as exc:
            if "404" not in str(exc):
                notes.append(f"stopped at {n}: {exc}")
                break
            post = None
        if not post:
            rows.append([n, "none"])
            continue
        at, vid, count, whole = post
        firsts[n] = vid
        rows.append([n, joined[2:16], at[2:16], count, "" if whole else "cut"])
    views = {}
    try:
        for v in client.videos(firsts.values()):
            views[v["id"]] = (v.get("statistics", {}).get("viewCount", "?"),
                              v.get("contentDetails", {}).get("duration", "?"))
    except (ApiError, QuotaBudgetExceeded) as exc:
        notes.append(f"first video views stopped: {exc}")
    for r in rows:
        if r[0] in firsts:
            r += views.get(firsts[r[0]], ("?", "?"))
    country.OUT.parent.mkdir(exist_ok=True)
    country.OUT.write_text("\n".join("|".join(map(str, r)) for r in rows), encoding="utf-8")
    emit("First post totals", "\n".join([f"channels {len(rows)}, units {client.units}"] + notes))
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(fetch() if sys.argv[1] == "fetch" else country.show(int(sys.argv[2])))
