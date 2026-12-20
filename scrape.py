"""Daily scrape of the Silicon Data H100 / A100 / B200 rental price indices and forward curves.

Spot: data/prices.csv. Forward curve (term + implied forward rates, 0-6 months): data/forwards.csv.

Each GPU page carries the last 30 daily readings, so every run re-reads a month
of history: a missed run, or a value Silicon Data revises later, is picked up
by the next successful run. Results are upserted into data/prices.csv.

Exit code 1 if any page yields fewer than MIN_ROWS rows (layout change / block),
after saving whatever the other pages produced.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

import sdi

MIN_ROWS = 20


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--gpus", default=",".join(sdi.GPUS), help="comma-separated slugs")
    ap.add_argument("--no-forward", action="store_true", help="skip the forward-curve page")
    args = ap.parse_args()

    now = datetime.now(timezone.utc)
    fresh: list[sdi.Reading] = []
    failed: list[str] = []

    for slug in args.gpus.split(","):
        url = sdi.BASE_URL + slug
        try:
            html = sdi.http_get(url).text
        except Exception as exc:  # noqa: BLE001 - report and carry on with the others
            print(f"::error::{slug}: fetch failed: {exc}")
            failed.append(slug)
            continue
        rows = sdi.parse_table(html, slug, source="live", observed_at=now)
        latest = f"{rows[-1].date} = {rows[-1].price_usd_per_hr}" if rows else "-"
        print(f"{slug}: {len(rows)} rows, latest {latest}")
        if len(rows) < MIN_ROWS:
            print(f"::error::{slug}: only {len(rows)} table rows parsed from {url} "
                  f"(expected ~30) - has the page layout changed?")
            failed.append(slug)
        fresh.extend(rows)

    merged, stats = sdi.merge(sdi.load(), fresh)
    sdi.save(merged)
    print(f"saved {len(merged)} rows to {sdi.DATA_FILE.name}: "
          f"{stats['added']} new, {stats['revised']} revised")

    # Forward curve: only today's curve is published, so this builds history day by day.
    if not args.no_forward:
        try:
            fwd = sdi.parse_forward(sdi.http_get(sdi.FORWARD_URL).text, source="live", observed_at=now)
        except Exception as exc:  # noqa: BLE001
            print(f"::error::forward curve: fetch/parse failed: {exc}")
            fwd = []
            failed.append("forward")
        gpus_seen = {p.gpu for p in fwd}
        if fwd:
            print(f"forward curve {fwd[0].date}: {len(fwd)} points for {', '.join(sorted(gpus_seen))}")
        missing = set(args.gpus.split(",")) - gpus_seen
        if missing and "forward" not in failed:
            print(f"::error::forward curve: no data for {', '.join(sorted(missing))} "
                  f"- has the page layout changed?")
            failed.append("forward")
        # Cross-check: month 0 of the curve is spot and should equal the daily index.
        spot = {(r.date, r.gpu): r.price_usd_per_hr for r in merged}
        for p in fwd:
            if p.tenor_months == "0" and (p.date, p.gpu) in spot:
                if abs(float(p.forward_rate) - float(spot[(p.date, p.gpu)])) > 0.011:
                    print(f"::warning::{p.gpu} {p.date}: curve spot {p.forward_rate} != "
                          f"index {spot[(p.date, p.gpu)]}")
        rows, added = sdi.merge_forwards(sdi.load_forwards(), fwd)
        sdi.save_forwards(rows)
        print(f"saved {len(rows)} rows to {sdi.FORWARD_FILE.name}: {added} new")

    cutoff = (now - timedelta(days=35)).date().isoformat()
    for w in sdi.sanity_warnings([r for r in merged if r.date >= cutoff]):
        print(f"::warning::large day-over-day move: {w}")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
