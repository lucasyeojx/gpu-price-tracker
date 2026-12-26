"""One-off backfill of past index values from the Internet Archive's Wayback Machine.

For every archived capture of the overview page and of each index's own page it extracts:
  * the embedded daily readings (up to 30 days; captures from late Sep 2026 on) -> daily history
  * the "Other Silicon Indices" price cards (older captures too)               -> sparse points

Raw captures are cached under cache/wayback/ so re-runs don't hit archive.org again.
Card dates are inferred from capture time; the script reports how often card
values agree with daily values where both exist, so you can judge that guess.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sdi

# Captures hold 30 days; taking one every 25 days leaves a 5-day overlap.
TABLE_STRIDE_DAYS = 25

CDX_URL = "https://web.archive.org/cdx/search/cdx"
SNAPSHOT_URL = "https://web.archive.org/web/{ts}id_/https://www.silicondata.com/{page}"
CACHE_DIR = Path(__file__).parent / "cache" / "wayback"
FORWARD_PAGE = "products/forward-curve"


# cache folder -> page. The hyperscaler and token series share a page with another index.
PAGES = {"overview": sdi.OVERVIEW_PAGE,
         **{slug: ix.page for slug, ix in sdi.INDICES.items()
            if slug in ("llm-token", "ram-gddr6") or ix.group == "neo-cloud"}}


def page_for(slug: str) -> str:
    return FORWARD_PAGE if slug == "forward-curve" else PAGES[slug]


def list_captures(slug: str) -> list[str]:
    """Timestamps of distinct (by content digest) 200-OK captures, oldest first."""
    params = (f"?url=silicondata.com/{page_for(slug)}"
              "&output=json&fl=timestamp,digest&filter=statuscode:200")
    rows = sdi.http_get(CDX_URL + params, timeout=120).json()[1:]
    seen, out = set(), []
    for ts, digest in rows:
        if digest not in seen:
            seen.add(digest)
            out.append(ts)
    return out


def get_capture(slug: str, ts: str, delay: float) -> tuple[str, bool]:
    path = CACHE_DIR / slug / f"{ts}.html"
    if path.exists():
        return path.read_text(encoding="utf-8"), False
    html = sdi.http_get(SNAPSHOT_URL.format(ts=ts, page=page_for(slug)), timeout=120).text
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    time.sleep(delay)  # be polite to archive.org
    return html, True


def card_vs_table_report(readings: list[sdi.Reading]) -> tuple[int, int]:
    table = {(r.date, r.index): r.price for r in readings if r.method == "table"}
    match = total = 0
    misses: list[str] = []
    for r in readings:
        if r.method != "card" or (r.date, r.index) not in table:
            continue
        total += 1
        if r.price == table[(r.date, r.index)]:
            match += 1
        elif len(misses) < 8:
            misses.append(f"    {r.index} {r.date}: card {r.price} vs table "
                          f"{table[(r.date, r.index)]} (captured {r.observed_at})")
    if total:
        print(f"card vs table check: {match}/{total} card values equal the table value "
              f"for the inferred date ({match / total:.0%})")
        print("\n".join(misses))
    else:
        print("card vs table check: no overlapping dates to compare")
    return match, total


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pages", default=",".join(PAGES), help="comma-separated: " + ", ".join(PAGES))
    ap.add_argument("--delay", type=float, default=1.5, help="seconds between archive.org fetches")
    ap.add_argument("--no-cards", action="store_true", help="only keep daily-table rows")
    ap.add_argument("--no-forward", action="store_true", help="skip the forward-curve page")
    ap.add_argument("--all", action="store_true",
                    help="fetch every capture, not just enough to cover each date")
    args = ap.parse_args()

    readings: list[sdi.Reading] = []
    for slug in args.pages.split(","):
        captures = list_captures(slug)
        print(f"{slug}: {len(captures)} distinct captures "
              f"({captures[0][:8]} .. {captures[-1][:8]})" if captures else f"{slug}: none")
        n_table = n_cards = fetched = skipped = 0
        last_table_at: datetime | None = None
        for i, ts in enumerate(captures, 1):
            seen_at = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            cached = (CACHE_DIR / slug / f"{ts}.html").exists()
            # Once captures carry 30 days of readings, one every TABLE_STRIDE days covers
            # every date; skip the others unless already cached (or --all is given).
            if (not args.all and not cached and last_table_at is not None
                    and seen_at - last_table_at < timedelta(days=TABLE_STRIDE_DAYS)
                    and i != len(captures)):
                skipped += 1
                continue
            try:
                html, was_fetched = get_capture(slug, ts, args.delay)
            except Exception as exc:  # noqa: BLE001
                print(f"  {ts}: skipped ({exc})", file=sys.stderr)
                continue
            fetched += was_fetched
            if slug == "overview":
                t, _ = sdi.parse_series(html, source="wayback", observed_at=seen_at)
            else:
                t, _ = sdi.parse_page(html, slug, source="wayback", observed_at=seen_at)
            per_index = Counter(r.index for r in t)
            if per_index and min(per_index.values()) >= 20:
                last_table_at = seen_at
            c = [] if args.no_cards else sdi.parse_cards(html, source="wayback", observed_at=seen_at)
            readings += t + c
            n_table += len(t)
            n_cards += len(c)
            if i % 10 == 0:
                print(f"  {i}/{len(captures)} captures processed")
        print(f"  -> {n_table} daily readings, {n_cards} card values ({fetched} downloaded, "
              f"{len(captures) - fetched - skipped} from cache, {skipped} skipped as redundant)")

    # Forward curve: archived copies before late Oct 2026 load the curve in an iframe
    # the archive did not keep, so these usually yield nothing; newer copies embed it.
    if not args.no_forward:
        fwd: list[sdi.ForwardPoint] = []
        caps = list_captures("forward-curve")
        for ts in caps:
            try:
                html, _ = get_capture("forward-curve", ts, args.delay)
            except Exception as exc:  # noqa: BLE001
                print(f"  forward {ts}: skipped ({exc})", file=sys.stderr)
                continue
            seen_at = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            fwd += sdi.parse_forward(html, source="wayback", observed_at=seen_at)
        rows, added = sdi.merge_forwards(sdi.load_forwards(), fwd)
        sdi.save_forwards(rows)
        print(f"forward-curve: {len(caps)} captures, {len({p.date for p in fwd})} curve dates "
              f"recovered, {added} new rows in {sdi.FORWARD_FILE.name}")

    # Drop card values far from the neighbouring daily series (e.g. 28 Jul 2026, whose
    # H100/A100 cards look like hyperscaler readings, 2-3x the neo-cloud index).
    bad = sdi.implausible_cards(readings + [r for r in sdi.load() if r.method == "table"])
    if bad:
        # One implausible card makes the whole capture suspect: drop all its cards.
        bad_caps = {r.observed_at for r in bad}
        dropped = [r for r in readings if r.method == "card" and r.observed_at in bad_caps]
        readings = [r for r in readings if not (r.method == "card" and r.observed_at in bad_caps)]
        print(f"dropped {len(dropped)} card values from {len(bad_caps)} suspect capture(s): "
              + ", ".join(sorted({f"{r.index} {r.date} {r.price}" for r in dropped})))

    match, total = card_vs_table_report(readings)
    report = sdi.DATA_FILE.parent / "backfill_report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps({"card_match": match, "card_total": total,
                                  "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                                 indent=2), encoding="utf-8")

    # Card rows only ever come from this script and are regenerated from the cache
    # each run, so drop the old ones (lets a changed dating rule take full effect).
    existing = sdi.load()
    if not args.no_cards:
        existing = [r for r in existing if r.method != "card"]
    merged, stats = sdi.merge(existing, readings)
    sdi.save(merged)
    print(f"saved {len(merged)} rows to {sdi.DATA_FILE.name}: "
          f"{stats['added']} new, {stats['revised']} replaced with a better/later value")

    by_index: dict[str, list[sdi.Reading]] = defaultdict(list)
    for r in merged:
        by_index[r.index].append(r)
    for slug, rs in by_index.items():
        tables = [r for r in rs if r.method == "table"]
        print(f"  {slug}: {len(rs)} days total, daily series from "
              f"{tables[0].date if tables else '-'}; earliest point {rs[0].date}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
