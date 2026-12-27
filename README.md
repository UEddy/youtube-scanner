# YouTube channel scanner

A personal research tool on the official YouTube Data API v3. Once a day it
looks for long-form videos from the last 45 days in the niches you name, then
checks the channels behind them and flags channels that launched in the last
90 days, including old accounts that only started uploading recently.

It runs on GitHub Actions in a private repository, so nothing runs on your
laptop. Your API key lives only in a GitHub secret.

## What you get each morning

Open the repo's **Actions** tab, pick the latest **Daily YouTube scan** run,
and the **Summary** page shows:

- **New channels:** name, niche, created date, first upload, subscribers,
  total views, video count, and the best video this scan found.
- **Top recent videos per niche:** title, channel, published date, views,
  length, channel subscribers.

The run also has a downloadable **youtube-scan** file with a styled
`report.html` and two CSVs (`channels.csv`, `videos.csv`).

A short plain-text version also appears as notices at the top of each run:
a summary with how many new channels and videos each niche turned up
(English and other languages counted apart), then for each niche the new
English channels and the top videos from small English channels (under 100K
subscribers). They are lists and counts of raw YouTube data, with no averages
or ratios, and they are removed with the run by the 25-day cleanup. GitHub
shows at most 10 notices per run, so keep to 4 niches.

## Check an idea before you make it

The **Originality check** workflow tells you whether a video idea is already
covered. Open **Actions**, pick **Originality check**, press **Run workflow**
and fill in:

- **idea:** the video's angle in one line.
- **phrases:** up to 5 search phrases, separated by `;`.
- **keywords:** optional words that define the angle, separated by commas.

It runs two English searches per phrase (last 12 months and all time, so at
most 10 search calls), reads views and dates for the results, and drops Shorts
and non-English videos. The run page then shows a verdict (already done well,
done but weak, or open) and the 15 closest videos. "Match %" is the tool's own
word overlap with your idea, not YouTube data.

Before it calls YouTube it counts today's scans and checks (the quota day
starts at midnight Pacific time) plus the daily scan still to come, and refuses
if the day's search calls could pass 90 of the 100 allowed. Its results are
removed with the run by the same 25-day cleanup. Settings are in
`config/originality.json`.

## What it uses and why it stops where it does

These are YouTube's rules for every API user (checked 12 Dec 2026 against
the [quota costs page](https://developers.google.com/youtube/v3/determine_quota_cost),
[Developer Policies](https://developers.google.com/youtube/terms/developer-policies) and
[Derived Metrics Policy](https://developers.google.com/youtube/terms/derived-metrics-policy)):

| Rule | What the scanner does |
|---|---|
| 10,000 units a day; search has its own cap of 100 calls a day | Default config uses 22 searches and well under 1,000 units a run, and refuses to go past 95 searches or 9,000 units |
| One Google Cloud project per tool, no extra projects for more quota | Uses one key from one project |
| No scraping YouTube | API calls only |
| Stats on channels you don't own may be kept 30 days at most | Nothing is committed to the repo; files expire after 25 days, and a cleanup job deletes runs (logs, summaries, files) older than 25 days |
| No "derived metrics" (ratios, growth rates, earnings estimates) unless YouTube accepts your Analytics & Reporting use case; no exemption for personal tools | Off by default. Turn on only after acceptance (see below) |

More search quota is free but needs YouTube's API Compliance Audit, through
the quota extension request. The same route lets an accepted tool show
ratios and earnings estimates and keep stats for up to 36 months.

## Setup (browser only, works on a phone)

### 1. Google Cloud: make the API key

1. Go to console.cloud.google.com and create a new project just for this
   tool (for example `yt-scanner`).
2. In **APIs & Services > Library**, find **YouTube Data API v3** and click
   **Enable**.
3. In **APIs & Services > Credentials**, click **Create credentials > API key**.
4. Open the new key. Under **API restrictions**, choose **Restrict key**,
   tick only **YouTube Data API v3**, and click **Save**.
5. Leave **Application restrictions** at None. GitHub's runners change IP
   address every run, so an IP restriction would block them. The API
   restriction above means a leaked key can only read public YouTube data.
6. Copy the key straight into the GitHub secret in step 2. Don't paste it
   into chat, email, a file or a commit. If it ever leaks, delete the key in
   Credentials and make a new one.

The YouTube Data API is free; there's no billing account to add.

### 2. GitHub: add the key and run it

1. In the private repo, go to **Settings > Secrets and variables > Actions >
   Secrets > New repository secret**. Name: `YOUTUBE_API_KEY`. Value: the key.
2. Go to **Actions**, open **Daily YouTube scan**, and click **Run workflow**
   for a first run. After that it runs every day at 07:17 Lagos time.
3. To change niches or keywords, open `config/niches.json` in the repo and
   edit it with the pencil icon. Keep keywords x durations x pages under
   `max_search_calls`.

### Cost

Free. GitHub Free includes $12 of Actions compute a month for private repos
(about 2,000 minutes on a standard Linux runner); a run takes about a minute,
so a month of daily runs uses roughly 30 to 60 minutes. With no payment
method on file, GitHub blocks runs past the allowance rather than charging.
Files use a few hundred KB of the 500 MB storage allowance.

## Turning on ratios and earnings estimates

Only after YouTube accepts your use case:

1. Apply through the YouTube API support form linked on the Derived Metrics
   Policy page, choosing **Section 5: Use Cases, API Integration, and Feature
   Implementation**, then **Analytics & Reporting**.
2. Once accepted, add a repository **variable** (Settings > Secrets and
   variables > Actions > Variables) named `DERIVED_METRICS_ACCEPTED` with
   value `yes`.

That adds views per day since launch, each video's views against the
channel's median, and a rough monthly earnings range from the RPM bands in
`config/rpm_ranges.json` (sources listed there). Every such figure is
labelled as the tool's own estimate, not YouTube data, as the policy requires.

## What it can't do

- **Keyword search volume:** no open Google API has it. The Google Trends API
  is in a closed alpha for selected testers, and its YouTube filter isn't
  documented. Unofficial Trends libraries scrape Google, so they're left out.
- **Monetization status:** the API doesn't say whether a channel earns.
- **History:** each run starts fresh and keeps nothing past 25 days, so there
  are no growth curves unless YouTube accepts the use case.
- **Exact subscribers:** the API returns subscriber counts rounded, and some
  channels hide them (shown as "hidden").
- **Wide discovery:** 100 searches a day, each returning up to 50 videos, is
  the ceiling without the audit.

## Files

- `ytscan/api.py`: API client with per-run quota guards; the key never
  appears in errors or logs.
- `ytscan/scan.py`: search, video and channel lookups, new-channel detection.
- `ytscan/derived.py`: ratios and estimates, off unless accepted.
- `ytscan/originality.py`: the on-demand idea check and its quota count.
- `ytscan/report.py`: job summary, run notices, HTML page and CSVs, with all titles escaped.
- `config/niches.json`: niches, keywords and budgets.
- `config/rpm_ranges.json`: RPM bands and their sources.
- `.github/workflows/scan.yml`: daily run plus 25-day cleanup. Actions are
  pinned to full commit SHAs; the workflow can't write code.
- `tests/test_scan.py`: offline tests against a fake API
  (`python3 -m unittest discover -s tests`).

No third-party Python packages: standard library only, Python 3.10 or newer.
