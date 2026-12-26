"""Daily scrape of every Silicon Data index and of the GPU forward curves.

Indices: data/prices.csv (12 series: GPU rental, LLM tokens, memory; see sdi.INDICES).
Forward curves (term + implied forward rates, 0-6 months; H100, A100, B200): data/forwards.csv.

The site's overview page carries the last 30 daily readings of every index, so one request
covers them all, and a missed run, or a value Silicon Data revises later, is picked up by the
next successful run. An index missing from the overview is read from its own page instead.

Exit code 1 if an index or curve can't be read (layout change / block), after saving
whatever was found.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

import sdi

MIN_ROWS = 20       # an index normally has 30 rows
MIN_ROWS_TOKEN = 7  # the token index's own page shows only about a week
STALE_DAYS = 4


def scrape_indices(now: datetime) -> tuple[list[sdi.Reading], list[str]]:
    rows: list[sdi.Reading] = []
    unknown: set[str] = set()
    failed: list[str] = []
    try:
        rows, unknown = sdi.parse_series(sdi.http_get(sdi.SITE + sdi.OVERVIEW_PAGE).text,
                                         source="live", observed_at=now)
    except Exception as exc:  # noqa: BLE001 - fall back to the individual pages
        print(f"::warning::overview page failed ({exc}); reading the index pages one by one")

    count = Counter(r.index for r in rows)
    pages: dict[str, list[sdi.Reading]] = {}
    for slug, ix in sdi.INDICES.items():
        if count[slug] >= MIN_ROWS:
            continue
        if ix.page not in pages:
            print(f"{slug}: {count[slug]} rows on the overview page, trying {ix.page}")
            try:
                pages[ix.page], _ = sdi.parse_page(sdi.http_get(sdi.SITE + ix.page).text, slug,
                                                   source="live", observed_at=now)
            except Exception as exc:  # noqa: BLE001 - report and carry on with the others
                print(f"::error::{slug}: fetch failed: {exc}")
                pages[ix.page] = []
        rows += [r for r in pages[ix.page] if r.index == slug]

    for slug, ix in sdi.INDICES.items():
        mine = sorted((r for r in rows if r.index == slug), key=lambda r: r.date)
        n = len({r.date for r in mine})
        print(f"{slug}: {n} rows, latest " + (f"{mine[-1].date} = {mine[-1].price} {ix.unit}" if mine else "-"))
        if n < (MIN_ROWS_TOKEN if ix.group == "llm-token" else MIN_ROWS):
            print(f"::error::{slug}: only {n} daily readings found (expected ~30) - has the page layout changed?")
            failed.append(slug)
        elif mine[-1].date < (now - timedelta(days=STALE_DAYS)).date().isoformat():
            print(f"::warning::{slug}: latest reading is from {mine[-1].date}")
    if unknown:
        print(f"::warning::the site publishes series this script doesn't track: {', '.join(sorted(unknown))} "
              f"- add them to sdi.INDICES")
    return rows, failed


def scrape_forwards(now: datetime, prices: list[sdi.Reading]) -> bool:
    """Save today's curves. Only the latest is published, so history builds day by day."""
    try:
        fwd = sdi.parse_forward(sdi.http_get(sdi.FORWARD_URL).text, source="live", observed_at=now)
    except Exception as exc:  # noqa: BLE001
        print(f"::error::forward curve: fetch/parse failed: {exc}")
        return False
    seen = {p.gpu for p in fwd}
    if fwd:
        print(f"forward curve {fwd[0].date}: {len(fwd)} points for {', '.join(sorted(seen))}")
    missing = set(sdi.FORWARD_GPUS) - seen
    if missing:
        print(f"::error::forward curve: no data for {', '.join(sorted(missing))} - has the page layout changed?")
    # Cross-check: month 0 of the curve is spot and should equal the daily index.
    spot = {(r.date, r.index): r.price for r in prices}
    for p in fwd:
        if p.tenor_months == "0" and (p.date, p.gpu) in spot:
            if abs(float(p.forward_rate) - float(spot[(p.date, p.gpu)])) > 0.011:
                print(f"::warning::{p.gpu} {p.date}: curve spot {p.forward_rate} != "
                      f"index {spot[(p.date, p.gpu)]}")
    rows, added = sdi.merge_forwards(sdi.load_forwards(), fwd)
    sdi.save_forwards(rows)
    print(f"saved {len(rows)} rows to {sdi.FORWARD_FILE.name}: {added} new")
    return not missing


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-forward", action="store_true", help="skip the forward-curve page")
    args = ap.parse_args()
    now = datetime.now(timezone.utc)

    fresh, failed = scrape_indices(now)
    merged, stats = sdi.merge(sdi.load(), fresh)
    sdi.save(merged)
    print(f"saved {len(merged)} rows to {sdi.DATA_FILE.name}: "
          f"{stats['added']} new, {stats['revised']} revised")
    if not args.no_forward and not scrape_forwards(now, merged):
        failed.append("forward")

    cutoff = (now - timedelta(days=35)).date().isoformat()
    for w in sdi.sanity_warnings([r for r in merged if r.date >= cutoff]):
        print(f"::warning::large day-over-day move: {w}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
