"""Run a scan: python3 -m ytscan [--config config/niches.json] [--out out]

Needs YOUTUBE_API_KEY in the environment (a GitHub Actions secret in the
scheduled workflow). The key is never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .api import YouTubeClient, http_transport
from .report import notice_commands, write_all
from .scan import run_scan

HERE = Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ytscan")
    ap.add_argument("--config", default=str(HERE / "config" / "niches.json"))
    ap.add_argument("--rpm", default=str(HERE / "config" / "rpm_ranges.json"))
    ap.add_argument("--out", default="out")
    args = ap.parse_args(argv)

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    rpm = json.loads(Path(args.rpm).read_text(encoding="utf-8"))

    max_search = min(int(config.get("max_search_calls", 60)), 95)  # 100/day hard cap
    max_units = min(int(config.get("max_units", 3000)), 9000)      # 10,000/day project cap

    key = os.environ.get("YOUTUBE_API_KEY", "")
    try:
        transport = http_transport(key)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    client = YouTubeClient(transport, max_search_calls=max_search, max_units=max_units)

    result = run_scan(client, config)
    summary = write_all(result, rpm, Path(args.out))

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as f:
            f.write(summary)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for line in notice_commands(result):
            print(line)
    print(f"Done: {sum(c.is_new for c in result.channels)} new channels, "
          f"{len(result.videos)} videos, {result.search_calls} search calls, "
          f"{result.units} units.")
    for w in result.warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 0 if result.videos or not result.warnings else 1


if __name__ == "__main__":
    sys.exit(main())
