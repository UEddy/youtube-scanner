"""Derived metrics: views per day, outlier ratio, rough earnings estimate.

YouTube's Developer Policies (III.E.4.h) say API clients must not use API data
to create new or derived metrics, unless the developer has accepted the
Derived Metrics amendment for an "Analytics & Reporting" use case
(https://developers.google.com/youtube/terms/derived-metrics-policy).
Nothing in that policy exempts personal tools, so this module stays off
until the repository variable DERIVED_METRICS_ACCEPTED is set to "yes",
which you should only do once YouTube has accepted your use case.

When on, every figure here is labelled as this tool's own estimate, not
YouTube data, and the earnings range as a third-party estimate that Google
has not approved, as that policy requires.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from statistics import median

from .scan import Channel, Video

LABEL = ("Own estimates, calculated by this tool from YouTube data. "
         "Not YouTube data and not approved by Google.")


def enabled() -> bool:
    return os.environ.get("DERIVED_METRICS_ACCEPTED", "").strip().lower() == "yes"


@dataclass
class ChannelEstimate:
    days_live: int
    views_per_day: float | None
    est_month_low: float | None
    est_month_high: float | None
    rpm_niche: str


def outlier_ratio(video: Video, channel: Channel) -> float | None:
    """Video views divided by the median views of the channel's other uploads."""
    others = [v.views for v in channel.uploads
              if v.id != video.id and v.views is not None]
    if len(others) < 3 or video.views is None:
        return None
    base = median(others)
    if base <= 0:
        return None
    return video.views / base


def channel_estimate(channel: Channel, now: datetime, config: dict,
                     rpm: dict) -> ChannelEstimate:
    launched = channel.first_upload_at or channel.created_at
    days = max(1, (now - launched).days)
    vpd = channel.views / days if channel.views is not None else None
    niche_key = _rpm_key(channel, config)
    band = rpm.get("niches", {}).get(niche_key)
    low = high = None
    if vpd is not None and band:
        monthly_views = vpd * 30
        low = monthly_views / 1000 * band["rpm_low"]
        high = monthly_views / 1000 * band["rpm_high"]
    return ChannelEstimate(days, vpd, low, high, niche_key)


def _rpm_key(channel: Channel, config: dict) -> str:
    for n in sorted(channel.niches):
        key = config["niches"].get(n, {}).get("rpm_niche")
        if key:
            return key
    return ""
