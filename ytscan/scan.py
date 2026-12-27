"""Scan logic: find recent long-form videos per niche keyword, then the
channels behind them, and flag channels that are new.

Everything returned here is raw YouTube data (dates, counts, titles), plus
the earliest upload date we saw. Ratios, growth rates and earnings estimates
live in derived.py and only run when the derived metrics switch is on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .api import ApiError, QuotaBudgetExceeded, YouTubeClient


@dataclass
class Video:
    id: str
    title: str
    channel_id: str
    channel_title: str
    published_at: datetime
    views: int | None
    likes: int | None
    comments: int | None
    duration_s: int | None
    niche: str = ""
    keyword: str = ""
    english: bool = True  # from the video's language fields and title script

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"


@dataclass
class Channel:
    id: str
    title: str
    handle: str
    country: str
    created_at: datetime
    subscribers: int | None  # None when the channel hides it
    views: int | None
    video_count: int | None
    uploads_playlist: str
    niches: set[str] = field(default_factory=set)
    hits: list[Video] = field(default_factory=list)      # search hits from this run
    uploads: list[Video] = field(default_factory=list)   # latest uploads (up to 50)
    first_upload_at: datetime | None = None              # only when all uploads were seen
    is_new: bool = False

    @property
    def english(self) -> bool:
        return any(v.english for v in self.hits) if self.hits else True

    @property
    def url(self) -> str:
        if self.handle:
            return f"https://www.youtube.com/{self.handle}"
        return f"https://www.youtube.com/channel/{self.id}"


@dataclass
class ScanResult:
    started_at: datetime
    config: dict
    channels: list[Channel]
    videos: list[Video]
    search_calls: int
    units: int
    warnings: list[str]


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


_DUR = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def parse_duration(value: str | None) -> int | None:
    if not value:
        return None
    m = _DUR.match(value)
    if not m:
        return None
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def is_english(snippet: dict) -> bool:
    """False when the video says it isn't English, or its title is mostly
    non-Latin script (Hindi, Telugu and so on). A search filter, not a metric."""
    for key in ("defaultAudioLanguage", "defaultLanguage"):
        lang = (snippet.get(key) or "").lower()
        if lang and not lang.startswith("en"):
            return False
    letters = [c for c in snippet.get("title", "") if c.isalpha()]
    if letters and sum(not c.isascii() for c in letters) / len(letters) > 0.3:
        return False
    return True


def _int(stats: dict, key: str) -> int | None:
    v = stats.get(key)
    return int(v) if v is not None else None


def _video_from_item(item: dict) -> Video:
    sn = item.get("snippet", {})
    st = item.get("statistics", {})
    cd = item.get("contentDetails", {})
    return Video(
        id=item["id"],
        title=sn.get("title", ""),
        channel_id=sn.get("channelId", ""),
        channel_title=sn.get("channelTitle", ""),
        published_at=parse_time(sn["publishedAt"]),
        views=_int(st, "viewCount"),
        likes=_int(st, "likeCount"),
        comments=_int(st, "commentCount"),
        duration_s=parse_duration(cd.get("duration")),
        english=is_english(sn),
    )


def _channel_from_item(item: dict) -> Channel:
    sn = item.get("snippet", {})
    st = item.get("statistics", {})
    hidden = st.get("hiddenSubscriberCount", False)
    return Channel(
        id=item["id"],
        title=sn.get("title", ""),
        handle=sn.get("customUrl", "") or "",
        country=sn.get("country", "") or "",
        created_at=parse_time(sn["publishedAt"]),
        subscribers=None if hidden else _int(st, "subscriberCount"),
        views=_int(st, "viewCount"),
        video_count=_int(st, "videoCount"),
        uploads_playlist=item.get("contentDetails", {})
        .get("relatedPlaylists", {}).get("uploads", ""),
    )


def run_scan(client: YouTubeClient, config: dict, now: datetime | None = None) -> ScanResult:
    now = now or datetime.now(timezone.utc)
    warnings: list[str] = []
    window = timedelta(days=int(config.get("video_window_days", 45)))
    max_age = timedelta(days=int(config.get("max_channel_age_days", 90)))
    min_len = int(config.get("min_video_seconds", 240))
    published_after = (now - window).strftime("%Y-%m-%dT%H:%M:%SZ")
    region = config.get("region", "US")
    language = config.get("language", "en")
    durations = config.get("durations", ["medium", "long"])
    pages = int(config.get("search_pages_per_keyword", 1))
    max_deep = int(config.get("max_channels_to_inspect", 150))

    # 1. Search: keyword x duration x pages.
    hit_meta: dict[str, tuple[str, str]] = {}  # video id -> (niche, keyword)
    try:
        for niche, spec in config["niches"].items():
            for kw in spec["keywords"]:
                for dur in durations:
                    token = None
                    for _ in range(pages):
                        body = client.search_videos(kw, published_after, dur, region,
                                                    language, token)
                        for it in body.get("items", []):
                            vid = it.get("id", {}).get("videoId")
                            if vid and vid not in hit_meta:
                                hit_meta[vid] = (niche, kw)
                        token = body.get("nextPageToken")
                        if not token:
                            break
    except QuotaBudgetExceeded as exc:
        warnings.append(f"Stopped searching early: {exc}")
    except ApiError as exc:
        warnings.append(f"Search failed: {exc}")

    # 2. Video details (views, duration, channel).
    videos: list[Video] = []
    try:
        for item in client.videos(hit_meta):
            v = _video_from_item(item)
            v.niche, v.keyword = hit_meta.get(v.id, ("", ""))
            if v.duration_s is not None and v.duration_s < min_len:
                continue  # drop Shorts and clips that slipped through
            videos.append(v)
    except (QuotaBudgetExceeded, ApiError) as exc:
        warnings.append(f"Video details incomplete: {exc}")

    # 3. Channel details.
    channels: dict[str, Channel] = {}
    try:
        for item in client.channels({v.channel_id for v in videos}):
            c = _channel_from_item(item)
            channels[c.id] = c
    except (QuotaBudgetExceeded, ApiError) as exc:
        warnings.append(f"Channel details incomplete: {exc}")

    for v in videos:
        c = channels.get(v.channel_id)
        if c:
            c.hits.append(v)
            c.niches.add(v.niche)

    # 4. Uploads for channels that might be new. A channel created long ago
    #    can still have launched content recently, so small channels get a
    #    look at their full upload list.
    candidates = [c for c in channels.values()
                  if now - c.created_at <= max_age
                  or (c.video_count is not None and c.video_count <= 50)]
    candidates.sort(key=lambda c: -(c.views or 0))
    if len(candidates) > max_deep:
        warnings.append(f"Inspected the {max_deep} biggest of {len(candidates)} candidate channels")
        candidates = candidates[:max_deep]

    for c in candidates:
        if not c.uploads_playlist:
            continue
        try:
            items = client.uploads(c.uploads_playlist)
            ids = [it["contentDetails"]["videoId"] for it in items
                   if it.get("contentDetails", {}).get("videoId")]
            c.uploads = [_video_from_item(i) for i in client.videos(ids)]
        except QuotaBudgetExceeded as exc:
            warnings.append(f"Stopped checking uploads early: {exc}")
            break
        except ApiError as exc:
            warnings.append(f"Uploads of {c.title} not read: {exc}")
            continue
        if c.uploads and c.video_count is not None and len(c.uploads) >= c.video_count:
            c.first_upload_at = min(v.published_at for v in c.uploads)

    for c in channels.values():
        c.is_new = (now - c.created_at <= max_age) or (
            c.first_upload_at is not None and now - c.first_upload_at <= max_age)

    ordered = sorted(channels.values(), key=lambda c: -(c.views or 0))
    videos.sort(key=lambda v: -(v.views or 0))
    return ScanResult(now, config, ordered, videos, client.search_calls,
                      client.units, warnings)
