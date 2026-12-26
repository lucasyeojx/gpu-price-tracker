# GPU rental price tracker (H100 · A100 · B200)

Collects the daily Silicon Data GPU rental price indices (neo-cloud readings,
tickers `SDH100RT`, `SDA100RT`, `SDB200RT`) into `data/prices.csv` and the daily
forward curves (term and implied forward rates, spot to 6 months) into
`data/forwards.csv`. It backfills earlier spot values from the Internet Archive's
Wayback Machine and publishes a static dashboard, including forward-minus-spot
spreads, at `docs/index.html`.

## Files

| Path | What it does |
|---|---|
| `scrape.py` | Daily job. Reads the 30-day table on each GPU page into `data/prices.csv`, and the forward curve page into `data/forwards.csv`. Fails (exit 1) if a page yields fewer than 20 rows or a GPU's curve is missing, which usually means the layout changed. Warns if the curve's month 0 differs from the spot index. |
| `backfill.py` | One-off. Pulls the same table (and, for older captures, the price cards) out of archived copies of the pages. Caches raw captures in `cache/` (not committed). |
| `build_dashboard.py` | Writes `docs/index.html` from `dashboard/template.html` with the data embedded. |
| `export_by_gpu.py` | Writes `docs/exports/gpu_spot_forward.xlsx` (one sheet per GPU: Date, Spot Price, Forward Price) and one CSV per GPU. Forward Price is the 6-month implied forward; use `--tenor N` for another month. |
| `sdi.py` | Shared fetching, parsing and CSV merge logic. |
| `.github/workflows/scrape-gpu-prices.yml` | Runs the scrape, dashboard build and exports daily and commits the results. |

## Run locally

```powershell
pip install -r requirements.txt
python backfill.py      # once; slow (archive.org rate limits), resumes from cache
python scrape.py        # today's values
python build_dashboard.py
python export_by_gpu.py # Excel and CSV files in docs/exports
start docs\index.html
```

The dashboard loads d3 from cdnjs, so it needs an internet connection to draw the charts.

## Put it on GitHub

1. Create a repository, push this folder, and make sure Actions are enabled.
2. The workflow commits back to the repo. If your account or organization restricts it, allow
   **Settings → Actions → General → Workflow permissions → Read and write**.
3. Optional: run the workflow once by hand (**Actions → Scrape GPU rental price indices → Run
   workflow**) and tick *backfill* to rebuild history on GitHub instead of locally.
4. Optional, to give someone a link: **Settings → Pages → Deploy from a branch → `main` /
   `/docs`**. On a free plan Pages sites are public even if the repo is private. See *Terms* below.

### Schedule and timezone

GitHub cron runs in UTC. Silicon Data publishes the day's value at roughly 11:00 to 12:15
New York time (inferred from Wayback capture times: 15:00 to 16:15 UTC in summer, 16:00 to
17:15 UTC in winter). The workflow runs at **18:30 UTC**, after publication in both EST and EDT,
plus a backup run at **23:30 UTC**. GitHub often starts
scheduled runs 3 to 5 hours late, which is still before the next day's value. A new forward curve
is published each day.
Each page carries 30 days, so late or skipped runs lose nothing. Committing data every day also
stops GitHub from disabling the schedule after 60 days without repository activity.

## Data (`data/prices.csv`)

| Column | Meaning |
|---|---|
| `date` | Index date (YYYY-MM-DD) |
| `gpu`, `ticker` | `h100`/`SDH100RT`, `a100`/`SDA100RT`, `b200`/`SDB200RT` |
| `price_usd_per_hr` | Index value, USD per GPU-hour, as published (2 dp) |
| `method` | `table` = from the 30-day daily table; `card` = from an older page's price cards, with the date inferred from capture time |
| `source` | `live` (daily scrape) or `wayback` (archived capture) |
| `observed_at` | UTC time the page was fetched or captured. When a date appears more than once, a `table` value beats a `card` value and the latest observation wins, so revisions replace old values. |

### Coverage

- **29 Sep 2026 onward:** complete daily series, no gaps (archived captures from 30 Oct 2026
  carry 30-day tables, and the daily job adds every day from now on).
- **Before 29 Sep 2026:** only 4 `card` readings (H100 and A100 on 10 Sep, H100 and B200 on
  23 Sep). Before 30 Oct the pages loaded their chart data with JavaScript, which the Wayback
  Machine did not save, so only the price cards remain. The backfill also discards:
  - cards captured between 14:00 and 17:30 UTC, where the date can't be inferred reliably;
  - pages where every card shows the same placeholder price (the 12–13 Aug captures all show "$68");
  - whole captures with a card more than 50% away from the GPU's nearest daily value (28 Jul:
    H100 $7.17 and A100 $3.71, which look like hyperscaler readings, not neo-cloud).
- **Full history before that:** not recoverable from the archive. Silicon Data sells it
  through its API.

`data/backfill_report.json` records how often card values match the daily table where both
exist (currently 116/116), which checks the card date rule.

## Forward curves (`data/forwards.csv`)

| Column | Meaning |
|---|---|
| `date` | Curve date, from the page's "As of …" label |
| `gpu`, `ticker` | As above |
| `tenor_months` | 0 (spot, equals the index) to 6 |
| `term_rate` | USD/GPU-hr to lock in a rental of this many months, starting today |
| `forward_rate` | Implied USD/GPU-hr for a 1-month rental starting this many months ahead |
| `source`, `observed_at` | As above |

**No forward history before the job's first run (curve of 19 Dec 2026).** The public page shows
only the latest curve. Archived copies from before late October 2026 loaded it in an iframe the
Wayback Machine did not keep, and there are no later archived copies yet. `backfill.py` still checks
the archive each run in case copies appear. Tenors beyond 6 months (to 36) and full forward history
are only in Silicon Data's paid portal/API.

The dashboard's spread is `forward_rate(m) − spot` (or `term_rate(m) − spot`), in $ or % of spot,
where spot is month 0 of the same curve.

## Terms

robots.txt on silicondata.com allows crawling. However, the site's
[terms of use](https://www.silicondata.com/terms-of-use) say site content may not be
reproduced, distributed, or stored in a database without Silicon Data's written consent, and they
allow downloading for personal, non-commercial use. Keep this to personal/academic use. Before
publishing the data or dashboard publicly (for example via a public repo or GitHub Pages), or
using it commercially, ask Silicon Data or use their licensed API
([docs.silicondata.com](https://docs.silicondata.com/introduction)).
