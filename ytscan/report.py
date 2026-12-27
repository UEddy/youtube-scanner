"""Write the scan out as a GitHub job summary (Markdown), an HTML page and CSVs.

Titles and channel names come from strangers, so every text field is escaped
for its format: HTML-escaped in the page, Markdown-escaped in the summary,
and guarded against spreadsheet formula injection in the CSVs.
"""

from __future__ import annotations

import csv
import html
import re
from datetime import datetime
from pathlib import Path

from . import derived
from .scan import Channel, ScanResult, Video

RETENTION_NOTE = ("Stats for channels you don't own are kept for at most 25 days "
                  "(YouTube allows 30), then deleted with the run.")


# ---------- formatting helpers ----------------------------------------------

def num(n: int | float | None) -> str:
    if n is None:
        return "hidden"
    n = float(n)
    for unit, div in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(n) >= div:
            return f"{n / div:.1f}{unit}".replace(".0" + unit, unit)
    return f"{n:.0f}"


def money(n: float | None) -> str:
    if n is None:
        return "n/a"
    return f"${n:,.0f}"


def day(d: datetime | None) -> str:
    return d.strftime("%d %b %Y") if d else "unknown"


def mins(s: int | None) -> str:
    return f"{s // 60} min" if s else ""


_MD = re.compile(r"([\\`*_{}\[\]<>()#+\-!|~@])")


def md(text: str) -> str:
    return _MD.sub(r"\\\1", text.replace("\n", " "))


def csv_safe(value):
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


# ---------- shared rows -------------------------------------------------------

def _best_hit(c: Channel) -> Video | None:
    return max(c.hits, key=lambda v: v.views or 0) if c.hits else None


def _derived_for(result: ScanResult, rpm: dict):
    if not derived.enabled():
        return None, {}
    est = {c.id: derived.channel_estimate(c, result.started_at, result.config, rpm)
           for c in result.channels}
    return est, {c.id: c for c in result.channels}


# ---------- Markdown job summary ---------------------------------------------

def markdown(result: ScanResult, rpm: dict) -> str:
    est, by_id = _derived_for(result, rpm)
    new = [c for c in result.channels if c.is_new]
    out = [
        f"# YouTube scan, {day(result.started_at)}",
        "",
        f"{len(new)} new channels and {len(result.videos)} recent long-form videos "
        f"found. Quota used: {result.search_calls} search calls, {result.units} units.",
        "",
    ]
    for w in result.warnings:
        out.append(f"> {md(w)}")
    if result.warnings:
        out.append("")

    out += ["## New channels (launched in the last "
            f"{result.config.get('max_channel_age_days', 90)} days)", ""]
    if new:
        head = "| Channel | Niche | Created | First upload | Subs | Views | Videos | Top video this scan |"
        sep = "|---|---|---|---|---|---|---|---|"
        if est:
            head += " Views/day* | Est. month* |"
            sep += "---|---|"
        out += [head, sep]
        for c in new:
            hit = _best_hit(c)
            row = (f"| [{md(c.title)}]({c.url}) | {', '.join(sorted(c.niches))} | "
                   f"{day(c.created_at)} | {day(c.first_upload_at)} | {num(c.subscribers)} | "
                   f"{num(c.views)} | {num(c.video_count)} | "
                   + (f"[{md(hit.title[:60])}]({hit.url}) ({num(hit.views)})" if hit else "")
                   + " |")
            if est:
                e = est[c.id]
                row += (f" {num(e.views_per_day)} | {money(e.est_month_low)} to "
                        f"{money(e.est_month_high)} |")
            out.append(row)
    else:
        out.append("None this run.")
    out.append("")

    for niche in result.config["niches"]:
        vids = [v for v in result.videos if v.niche == niche][:10]
        out += [f"## Top recent videos: {md(niche)}", ""]
        if not vids:
            out += ["None found.", ""]
            continue
        head = "| Video | Channel | Published | Views | Length | Channel subs |"
        sep = "|---|---|---|---|---|---|"
        if est:
            head += " vs channel median* |"
            sep += "---|"
        out += [head, sep]
        for v in vids:
            c = by_id.get(v.channel_id) if est else _find(result, v.channel_id)
            row = (f"| [{md(v.title[:70])}]({v.url}) | {md(v.channel_title)} | "
                   f"{day(v.published_at)} | {num(v.views)} | {mins(v.duration_s)} | "
                   f"{num(c.subscribers) if c else ''} |")
            if est:
                r = derived.outlier_ratio(v, c) if c else None
                row += f" {f'{r:.1f}x' if r else 'n/a'} |"
            out.append(row)
        out.append("")

    if est:
        out += [f"\\* {derived.LABEL} Earnings assume a monetized, long-form, mostly "
                "US audience; sources are in config/rpm_ranges.json.", ""]
    out += [f"Data from the YouTube Data API. {RETENTION_NOTE}"]
    return "\n".join(out) + "\n"


def _find(result: ScanResult, channel_id: str) -> Channel | None:
    for c in result.channels:
        if c.id == channel_id:
            return c
    return None


# ---------- CSV ------------------------------------------------------------------

def write_csvs(result: ScanResult, rpm: dict, folder: Path) -> None:
    est, _ = _derived_for(result, rpm)
    with open(folder / "channels.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        head = ["channel", "url", "niches", "new", "created", "first_upload",
                "country", "subscribers", "views", "videos"]
        if est:
            head += ["views_per_day_estimate", "est_month_low_usd", "est_month_high_usd"]
        w.writerow(head)
        for c in result.channels:
            row = [c.title, c.url, " ".join(sorted(c.niches)), c.is_new,
                   c.created_at.date().isoformat(),
                   c.first_upload_at.date().isoformat() if c.first_upload_at else "",
                   c.country, c.subscribers, c.views, c.video_count]
            if est:
                e = est[c.id]
                row += [round(e.views_per_day or 0), round(e.est_month_low or 0),
                        round(e.est_month_high or 0)]
            w.writerow([csv_safe(x) for x in row])
    with open(folder / "videos.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["niche", "keyword", "title", "url", "channel", "published",
                    "views", "likes", "comments", "seconds"])
        for v in result.videos:
            w.writerow([csv_safe(x) for x in [
                v.niche, v.keyword, v.title, v.url, v.channel_title,
                v.published_at.date().isoformat(), v.views, v.likes, v.comments,
                v.duration_s]])


# ---------- HTML -----------------------------------------------------------------

CSS = """
:root{--bg:#0d0f0c;--panel:#151912;--line:#2a3124;--ink:#e9f0df;--dim:#8f9a82;
--acc:#c6ff4a;--warn:#ffb547}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1180px;margin:0 auto;padding:40px 20px 80px}
.kicker{font:600 12px ui-monospace,monospace;letter-spacing:.18em;text-transform:uppercase;color:var(--acc)}
h1{font-size:44px;line-height:1.05;margin:8px 0 6px;letter-spacing:-.02em}
h2{font-size:22px;margin:48px 0 12px;letter-spacing:-.01em}
.meta{color:var(--dim)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:28px 0}
.stat{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px}
.stat b{display:block;font:700 30px ui-monospace,monospace;color:var(--acc)}
.stat span{color:var(--dim);font-size:13px}
.warn{border-left:3px solid var(--warn);padding:8px 12px;background:#221b10;margin:6px 0;border-radius:6px}
.table{overflow-x:auto;border:1px solid var(--line);border-radius:14px;background:var(--panel)}
table{border-collapse:collapse;width:100%;min-width:760px}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}
th{font:600 11px ui-monospace,monospace;letter-spacing:.12em;text-transform:uppercase;color:var(--dim)}
tr:last-child td{border-bottom:0}td.n{font-family:ui-monospace,monospace;white-space:nowrap}
a{color:var(--ink);text-decoration:none;border-bottom:1px solid var(--line)}a:hover{color:var(--acc);border-color:var(--acc)}
.tag{display:inline-block;font:600 11px ui-monospace,monospace;padding:2px 8px;border-radius:99px;
border:1px solid var(--line);color:var(--dim);margin-right:4px}
.est{color:var(--warn)}footer{margin-top:56px;color:var(--dim);font-size:13px}
"""


def _e(s: str) -> str:
    return html.escape(s, quote=True)


def html_page(result: ScanResult, rpm: dict) -> str:
    est, by_id = _derived_for(result, rpm)
    new = [c for c in result.channels if c.is_new]
    p = ["<!doctype html><html lang='en'><head><meta charset='utf-8'>",
         "<meta name='viewport' content='width=device-width,initial-scale=1'>",
         "<meta name='referrer' content='no-referrer'>",
         "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'\">",
         f"<title>YouTube scan {day(result.started_at)}</title><style>{CSS}</style></head><body><main>",
         "<div class='kicker'>Channel scanner</div>",
         f"<h1>What took off, {day(result.started_at)}</h1>",
         f"<div class='meta'>Videos from the last {result.config.get('video_window_days', 45)} days, "
         f"channels launched in the last {result.config.get('max_channel_age_days', 90)} days.</div>",
         "<div class='stats'>",
         f"<div class='stat'><b>{len(new)}</b><span>new channels</span></div>",
         f"<div class='stat'><b>{len(result.videos)}</b><span>recent long-form videos</span></div>",
         f"<div class='stat'><b>{result.search_calls}/100</b><span>search calls used today</span></div>",
         f"<div class='stat'><b>{result.units:,}</b><span>quota units used</span></div>",
         "</div>"]
    for w in result.warnings:
        p.append(f"<div class='warn'>{_e(w)}</div>")

    p.append("<h2>New channels</h2>")
    if new:
        head = ["Channel", "Niche", "Created", "First upload", "Subs", "Views", "Videos", "Top video this scan"]
        if est:
            head += ["Views/day*", "Est. month*"]
        p.append("<div class='table'><table><thead><tr>" +
                 "".join(f"<th>{h}</th>" for h in head) + "</tr></thead><tbody>")
        for c in new:
            hit = _best_hit(c)
            cells = [f"<a href='{_e(c.url)}' rel='noreferrer'>{_e(c.title)}</a>",
                     "".join(f"<span class='tag'>{_e(n)}</span>" for n in sorted(c.niches)),
                     day(c.created_at), day(c.first_upload_at)]
            row = "".join(f"<td>{x}</td>" for x in cells)
            row += "".join(f"<td class='n'>{x}</td>" for x in
                           (num(c.subscribers), num(c.views), num(c.video_count)))
            row += (f"<td><a href='{_e(hit.url)}' rel='noreferrer'>{_e(hit.title)}</a> "
                    f"<span class='meta'>{num(hit.views)}</span></td>" if hit else "<td></td>")
            if est:
                e = est[c.id]
                row += (f"<td class='n est'>{num(e.views_per_day)}</td><td class='n est'>"
                        f"{money(e.est_month_low)} to {money(e.est_month_high)}</td>")
            p.append(f"<tr>{row}</tr>")
        p.append("</tbody></table></div>")
    else:
        p.append("<p class='meta'>None this run.</p>")

    for niche in result.config["niches"]:
        vids = [v for v in result.videos if v.niche == niche][:15]
        p.append(f"<h2>Top recent videos: {_e(niche)}</h2>")
        if not vids:
            p.append("<p class='meta'>None found.</p>")
            continue
        head = ["Video", "Channel", "Published", "Views", "Length", "Channel subs"]
        if est:
            head.append("vs channel median*")
        p.append("<div class='table'><table><thead><tr>" +
                 "".join(f"<th>{h}</th>" for h in head) + "</tr></thead><tbody>")
        for v in vids:
            c = _find(result, v.channel_id)
            row = (f"<td><a href='{_e(v.url)}' rel='noreferrer'>{_e(v.title)}</a></td>"
                   f"<td>{_e(v.channel_title)}</td><td>{day(v.published_at)}</td>"
                   f"<td class='n'>{num(v.views)}</td><td class='n'>{mins(v.duration_s)}</td>"
                   f"<td class='n'>{num(c.subscribers) if c else ''}</td>")
            if est:
                r = derived.outlier_ratio(v, c) if c else None
                row += f"<td class='n est'>{f'{r:.1f}x' if r else 'n/a'}</td>"
            p.append(f"<tr>{row}</tr>")
        p.append("</tbody></table></div>")

    p.append("<footer>")
    if est:
        p.append(f"<p class='est'>* {_e(derived.LABEL)} Earnings assume a monetized, "
                 "long-form, mostly US audience; sources are in config/rpm_ranges.json.</p>")
    p.append(f"<p>Data from the YouTube Data API. {_e(RETENTION_NOTE)}</p></footer>")
    p.append("</main></body></html>")
    return "\n".join(p)


def write_all(result: ScanResult, rpm: dict, folder: Path) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    summary = markdown(result, rpm)
    (folder / "summary.md").write_text(summary, encoding="utf-8")
    (folder / "report.html").write_text(html_page(result, rpm), encoding="utf-8")
    write_csvs(result, rpm, folder)
    return summary


# ---------- Run notices (readable through the GitHub API) -------------------
# Each run also shows a short plain-text report as notices on the run page.
# They belong to the run, so the 25-day cleanup removes them with it.

NOTICE_LIMIT = 3500  # stays well under GitHub's per-notice size limit


def _clip(lines: list[str]) -> str:
    text = "\n".join(lines)
    if len(text) > NOTICE_LIMIT:
        text = text[: NOTICE_LIMIT - 20].rsplit("\n", 1)[0] + "\n(cut for length)"
    return text


SMALL_CHANNEL_SUBS = 100_000  # "small" for the breakout list; hidden counts as small


def _channel_line(c: Channel) -> str:
    hit = _best_hit(c)
    return (f"- {c.title} {c.url} | created {day(c.created_at)} | first upload "
            f"{day(c.first_upload_at)} | subs {num(c.subscribers)} | views {num(c.views)} | "
            f"videos {num(c.video_count)}"
            + (f" | top: {hit.title[:60]} ({num(hit.views)})" if hit else ""))


def notices(result: ScanResult) -> list[tuple[str, str]]:
    """Plain-text (title, message) pairs for the run page. Raw YouTube data
    only: lists and counts of what this scan found, no averages or ratios."""
    niches = list(result.config["niches"])
    by_id = {c.id: c for c in result.channels}
    lines = [f"{sum(c.is_new for c in result.channels)} new channels and "
             f"{len(result.videos)} recent long-form videos found. Quota: "
             f"{result.search_calls} search calls, {result.units} units.",
             "Found per niche (English / other language):"]
    for n in niches:
        new = [c for c in result.channels if c.is_new and n in c.niches]
        vids = [v for v in result.videos if v.niche == n]
        lines.append(f"- {n}: new channels {sum(c.english for c in new)} / "
                     f"{sum(not c.english for c in new)}; videos "
                     f"{sum(v.english for v in vids)} / {sum(not v.english for v in vids)}")
    lines += [f"Warning: {w}" for w in result.warnings]
    other = [c for c in result.channels if c.is_new and not c.english][:5]
    if other:
        lines.append("Biggest new non-English channels: " + "; ".join(
            f"{c.title} ({', '.join(sorted(c.niches))})" for c in other))
    out = [(f"Scan summary {day(result.started_at)}", _clip(lines))]

    for n in niches:
        new = [c for c in result.channels if c.is_new and c.english and n in c.niches]
        out.append((f"New English channels: {n}",
                    _clip([_channel_line(c) for c in new[:25]] or ["None found."])))
    for n in niches:
        rows = []
        for v in result.videos:
            c = by_id.get(v.channel_id)
            if v.niche != n or not v.english or not c:
                continue
            if c.subscribers is not None and c.subscribers >= SMALL_CHANNEL_SUBS:
                continue
            rows.append(f"- {v.title[:70]} | {v.channel_title} | subs {num(c.subscribers)}"
                        f"{' | new channel' if c.is_new else ''} | views {num(v.views)} | "
                        f"{day(v.published_at)} | {mins(v.duration_s)} | {v.url}")
            if len(rows) == 12:
                break
        out.append((f"Small English channels, top videos: {n}",
                    _clip(rows or ["None found."])))
    return out


def _cmd_escape(text: str, prop: bool = False) -> str:
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if prop:
        text = text.replace(":", "%3A").replace(",", "%2C")
    return text


def notice_commands(result: ScanResult) -> list[str]:
    # GitHub shows at most 10 notices per step, so 4 niches is the most that fits.
    return [f"::notice title={_cmd_escape(t, True)}::{_cmd_escape(m)}"
            for t, m in notices(result)][:10]
