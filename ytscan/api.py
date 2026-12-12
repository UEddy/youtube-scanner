"""Minimal YouTube Data API v3 client (standard library only).

Quota rules this client enforces (YouTube docs, read 2026-12-12):
  * Default project quota is 10,000 units a day, reset at midnight Pacific Time.
  * search.list costs 1 unit but has its own bucket of 100 calls a day.
  * channels.list, videos.list and playlistItems.list cost 1 unit each.
The client refuses to go past the per-run budgets set in config, so one run can
never burn the whole day's quota.

The API key is read from the environment by the caller and never logged.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Iterable

BASE_URL = "https://www.googleapis.com/youtube/v3/"
COST = {"search": 1, "videos": 1, "channels": 1, "playlistItems": 1}

# A transport takes (endpoint, params) and returns the decoded JSON body.
Transport = Callable[[str, dict], dict]


class QuotaBudgetExceeded(RuntimeError):
    """Raised when a call would go past this run's own budget."""


class ApiError(RuntimeError):
    pass


def http_transport(api_key: str, timeout: float = 20.0) -> Transport:
    """Real HTTPS transport. The key is added here and kept out of errors."""
    if not api_key or len(api_key) < 20:
        raise ValueError("YOUTUBE_API_KEY is missing or looks wrong")

    def call(endpoint: str, params: dict) -> dict:
        query = dict(params)
        query["key"] = api_key
        url = BASE_URL + endpoint + "?" + urllib.parse.urlencode(query, doseq=True)
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                reason = _error_reason(body)
                if exc.code in (500, 503) and attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                # Never include the URL: it carries the key.
                raise ApiError(f"{endpoint}: HTTP {exc.code} {reason}") from None
            except urllib.error.URLError as exc:
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise ApiError(f"{endpoint}: network error {exc.reason}") from None
        raise ApiError(f"{endpoint}: gave up after retries")

    return call


def _error_reason(body: str) -> str:
    try:
        err = json.loads(body).get("error", {})
        reasons = [e.get("reason", "") for e in err.get("errors", [])]
        return ",".join(r for r in reasons if r) or err.get("message", "")[:120]
    except (ValueError, AttributeError):
        return ""


@dataclass
class YouTubeClient:
    transport: Transport
    max_search_calls: int = 60
    max_units: int = 3000
    search_calls: int = 0
    units: int = 0
    log: list[str] = field(default_factory=list)

    def _get(self, endpoint: str, params: dict) -> dict:
        if endpoint == "search":
            if self.search_calls + 1 > self.max_search_calls:
                raise QuotaBudgetExceeded(
                    f"search budget for this run ({self.max_search_calls}) used up")
            self.search_calls += 1
        else:
            if self.units + COST[endpoint] > self.max_units:
                raise QuotaBudgetExceeded(
                    f"unit budget for this run ({self.max_units}) used up")
            self.units += COST[endpoint]
        return self.transport(endpoint, params)

    # --- endpoints -------------------------------------------------------

    def search_videos(self, q: str, published_after: str, duration: str,
                      region: str, language: str, page_token: str | None = None) -> dict:
        params = {
            "part": "snippet",
            "type": "video",
            "q": q,
            "order": "viewCount",
            "publishedAfter": published_after,
            "videoDuration": duration,
            "regionCode": region,
            "relevanceLanguage": language,
            "maxResults": 50,
        }
        if page_token:
            params["pageToken"] = page_token
        return self._get("search", params)

    def search_relevance(self, q: str, published_after: str | None, region: str,
                         language: str, max_results: int = 25) -> dict:
        """One page of the most relevant videos for q (1 search call)."""
        params = {
            "part": "snippet",
            "type": "video",
            "q": q,
            "order": "relevance",
            "regionCode": region,
            "relevanceLanguage": language,
            "maxResults": max_results,
        }
        if published_after:
            params["publishedAfter"] = published_after
        return self._get("search", params)

    def videos(self, ids: Iterable[str]) -> list[dict]:
        out: list[dict] = []
        for chunk in _chunks(list(dict.fromkeys(ids)), 50):
            body = self._get("videos", {
                "part": "snippet,statistics,contentDetails",
                "id": ",".join(chunk),
                "maxResults": 50,
            })
            out.extend(body.get("items", []))
        return out

    def channels(self, ids: Iterable[str]) -> list[dict]:
        out: list[dict] = []
        for chunk in _chunks(list(dict.fromkeys(ids)), 50):
            body = self._get("channels", {
                "part": "snippet,statistics,contentDetails",
                "id": ",".join(chunk),
                "maxResults": 50,
            })
            out.extend(body.get("items", []))
        return out

    def uploads(self, playlist_id: str) -> list[dict]:
        """Latest 50 uploads of a channel (one page, 1 unit)."""
        body = self._get("playlistItems", {
            "part": "contentDetails",
            "playlistId": playlist_id,
            "maxResults": 50,
        })
        return body.get("items", [])


def _chunks(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]
