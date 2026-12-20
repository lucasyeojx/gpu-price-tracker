"""Shared helpers for scraping the Silicon Data GPU rental price indices.

Two kinds of readings can be pulled out of a GPU index page:

* ``table`` - the "daily readings" table (last 30 days of the page's own GPU).
  Present on pages from about 30 Oct 2026 onward.
* ``card``  - the "Other Silicon Indices" cards, one latest price per *other* GPU.
  Present on older pages too, so they are the only source before the table existed.
"""

from __future__ import annotations

import csv
import re
import sys
import time
from dataclasses import dataclass, asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.silicondata.com/products/silicon-index/"

# slug -> (display name on the site, Bloomberg-style ticker)
GPUS: dict[str, tuple[str, str]] = {
    "h100": ("H100", "SDH100RT"),
    "a100": ("A100", "SDA100RT"),
    "b200": ("B200", "SDB200RT"),
}
NAME_TO_SLUG = {name: slug for slug, (name, _) in GPUS.items()}

# The day's value appears on the site at roughly 11:00-12:15 New York time
# (inferred from Wayback captures: same-day value seen at 15:21 UTC in October,
# previous day's still showing at 16:26 UTC in November). A card captured before
# AMBIGUOUS_FROM_UTC shows the previous day; after AMBIGUOUS_TO_UTC, the same day;
# in between it could be either, so such cards are dropped.
AMBIGUOUS_FROM_UTC = 14.0
AMBIGUOUS_TO_UTC = 17.5

DATA_FILE = Path(__file__).parent / "data" / "prices.csv"
FIELDS = ["date", "gpu", "ticker", "price_usd_per_hr", "method", "source", "observed_at"]

USER_AGENT = "gpu-index-tracker/1.0 (personal research; python-requests)"
_DATE_FMT = "%b %d, %Y"  # e.g. "Dec 19, 2026"


@dataclass
class Reading:
    date: str            # YYYY-MM-DD, the index date
    gpu: str             # slug: h100 / a100 / b200
    ticker: str
    price_usd_per_hr: str
    method: str          # table | card
    source: str          # live | wayback
    observed_at: str     # ISO-8601 UTC time the page was fetched / captured


# --------------------------------------------------------------------------- HTTP

_session: requests.Session | None = None


def http_get(url: str, *, retries: int = 4, timeout: int = 60) -> requests.Response:
    """GET with a shared session and exponential backoff on 429 / 5xx / network errors."""
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers["User-Agent"] = USER_AGENT
    delay = 5.0
    for attempt in range(retries + 1):
        try:
            resp = _session.get(url, timeout=timeout)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise requests.HTTPError(f"HTTP {resp.status_code}", response=resp)
            resp.raise_for_status()
            return resp
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if attempt == retries or (status is not None and 400 <= status < 500 and status != 429):
                raise
            print(f"  retry {attempt + 1}/{retries} after {exc} ({url})", file=sys.stderr)
            time.sleep(delay)
            delay *= 2
    raise AssertionError("unreachable")


# ------------------------------------------------------------------------- parsing

_PRICE_RE = re.compile(r"^\$?\s*([0-9]+(?:\.[0-9]+)?)$")


def parse_table(html: str, slug: str, *, source: str, observed_at: datetime) -> list[Reading]:
    """Rows of the page's daily-readings table (date header cell + price cell)."""
    name, ticker = GPUS[slug]
    soup = BeautifulSoup(html, "html.parser")
    out: list[Reading] = []
    for row in soup.select("table tr"):
        th, td = row.find("th", attrs={"scope": "row"}), row.find("td")
        if not th or not td:
            continue
        try:
            d = datetime.strptime(th.get_text(strip=True), _DATE_FMT).date()
        except ValueError:
            continue
        m = _PRICE_RE.match(td.get_text(strip=True))
        if not m:
            continue
        out.append(Reading(d.isoformat(), slug, ticker, m.group(1), "table", source,
                           _iso(observed_at)))
    return out


def card_date(observed_at: datetime) -> date | None:
    """Index date a 'latest price' card refers to, given when the page was seen
    (None when the capture falls in the window where either day is possible)."""
    t = observed_at.astimezone(timezone.utc)
    h = t.hour + t.minute / 60
    if h < AMBIGUOUS_FROM_UTC:
        return t.date() - timedelta(days=1)
    if h >= AMBIGUOUS_TO_UTC:
        return t.date()
    return None


def parse_cards(html: str, *, source: str, observed_at: datetime) -> list[Reading]:
    """Latest price of each tracked GPU shown in the 'Other Silicon Indices' cards."""
    soup = BeautifulSoup(html, "html.parser")
    out: list[Reading] = []
    cd = card_date(observed_at)
    if cd is None:
        return out
    d = cd.isoformat()
    for a in soup.select('a[href*="/products/silicon-index/"]'):
        h3 = a.find("h3")
        if not h3:
            continue
        slug = NAME_TO_SLUG.get(h3.get_text(strip=True))
        if not slug:
            continue
        price = None
        for span in a.find_all("span"):
            m = _PRICE_RE.match(span.get_text(strip=True))
            if m and span.get_text(strip=True).startswith("$"):
                price = m.group(1)
                break
        if price:
            out.append(Reading(d, slug, GPUS[slug][1], price, "card", source, _iso(observed_at)))
    # Some captures (e.g. 13 Aug 2026) show the same placeholder price on every card,
    # including GPUs we don't track; treat such a page as having no readings.
    all_prices = {m.group(1) for a in soup.select('a[href*="/products/silicon-index/"]') if a.find("h3")
                  for s in a.find_all("span")
                  if (m := _PRICE_RE.match(s.get_text(strip=True))) and s.get_text(strip=True).startswith("$")}
    if len(all_prices) == 1 and sum(1 for a in soup.select('a[href*="/products/silicon-index/"]') if a.find("h3")) >= 3:
        return []
    return out


def implausible_cards(readings: list[Reading], max_rel_diff: float = 0.5) -> list[Reading]:
    """Card readings more than `max_rel_diff` away from the GPU's nearest daily-table value."""
    tables: dict[str, list[tuple[date, float]]] = {}
    for r in readings:
        if r.method == "table":
            tables.setdefault(r.gpu, []).append((date.fromisoformat(r.date), float(r.price_usd_per_hr)))
    bad = []
    for r in readings:
        if r.method != "card" or r.gpu not in tables:
            continue
        d = date.fromisoformat(r.date)
        _, ref = min(tables[r.gpu], key=lambda t: abs((t[0] - d).days))
        if abs(float(r.price_usd_per_hr) / ref - 1) > max_rel_diff:
            bad.append(r)
    return bad


# ---------------------------------------------------------------------------- store

def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(path: Path = DATA_FILE) -> list[Reading]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return [Reading(**{k: row[k] for k in FIELDS}) for row in csv.DictReader(f)]


def _rank(r: Reading) -> tuple[int, str]:
    # A table row beats a card; among equals, the most recent observation wins
    # (so later revisions by Silicon Data replace earlier values).
    return (2 if r.method == "table" else 1, r.observed_at)


def merge(existing: list[Reading], new: list[Reading]) -> tuple[list[Reading], dict[str, int]]:
    best: dict[tuple[str, str], Reading] = {(r.date, r.gpu): r for r in existing}
    stats = {"added": 0, "revised": 0}
    for r in new:
        key = (r.date, r.gpu)
        cur = best.get(key)
        if cur is None:
            best[key] = r
            stats["added"] += 1
        elif _rank(r) > _rank(cur):
            if r.price_usd_per_hr != cur.price_usd_per_hr:
                stats["revised"] += 1
            best[key] = r
    rows = sorted(best.values(), key=lambda r: (r.date, r.gpu))
    return rows, stats


def save(rows: list[Reading], path: Path = DATA_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(asdict(r) for r in rows)
    tmp.replace(path)


# ------------------------------------------------------------------- forward curve
#
# /products/forward-curve embeds the latest curves in its Next.js payload as
#   {"data":{"h100":{"asOf":"As of Dec 19, 2026","points":[{"month":0,"termRate":3.18,
#    "forwardRate":3.18}, ... month 6]}, "a100":{...}, "b200":{...}}}
# month 0 is spot (equals the daily index). Only the latest curve is on the page,
# so history accumulates one curve per day from the date the job starts.

FORWARD_URL = "https://www.silicondata.com/products/forward-curve"
FORWARD_FILE = Path(__file__).parent / "data" / "forwards.csv"
FORWARD_FIELDS = ["date", "gpu", "ticker", "tenor_months", "term_rate", "forward_rate",
                  "source", "observed_at"]


@dataclass
class ForwardPoint:
    date: str           # curve date (YYYY-MM-DD, from the page's "As of ...")
    gpu: str
    ticker: str
    tenor_months: str   # 0 = spot, 1..6 months ahead
    term_rate: str      # USD/GPU-hr to lock in a rental of this length today
    forward_rate: str   # implied USD/GPU-hr for a 1-month rental starting this far ahead
    source: str         # live | wayback
    observed_at: str


def _extract_object(text: str, start: int) -> str:
    """Balanced-brace JSON object starting at text[start] == '{' (string-aware)."""
    depth, in_str, esc = 0, False, False
    for k in range(start, len(text)):
        ch = text[k]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:k + 1]
    raise ValueError("unbalanced JSON object")


def parse_forward(html: str, *, source: str, observed_at: datetime) -> list[ForwardPoint]:
    import json
    # The payload sits inside JS string literals, so its quotes arrive escaped.
    text = html.replace('\\"', '"')
    m = re.search(r'\{"data":\{"(?:h100|a100|b200)":\{"asOf"', text)
    if not m:
        return []
    data = json.loads(_extract_object(text, m.start()))["data"]
    out: list[ForwardPoint] = []
    for slug, curve in data.items():
        if slug not in GPUS:
            continue
        am = re.search(r"([A-Za-z]{3} \d{1,2}, \d{4})", curve.get("asOf", ""))
        if am:
            d = datetime.strptime(am.group(1), _DATE_FMT).date().isoformat()
        else:
            cd = card_date(observed_at)
            if cd is None:
                continue
            d = cd.isoformat()
        for p in curve.get("points", []):
            out.append(ForwardPoint(d, slug, GPUS[slug][1], str(int(p["month"])),
                                    f'{float(p["termRate"]):.4f}', f'{float(p["forwardRate"]):.4f}',
                                    source, _iso(observed_at)))
    return out


def load_forwards(path: Path = FORWARD_FILE) -> list[ForwardPoint]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return [ForwardPoint(**{k: row[k] for k in FORWARD_FIELDS}) for row in csv.DictReader(f)]


def merge_forwards(existing: list[ForwardPoint], new: list[ForwardPoint]) -> tuple[list[ForwardPoint], int]:
    best = {(p.date, p.gpu, p.tenor_months): p for p in existing}
    added = 0
    for p in new:
        key = (p.date, p.gpu, p.tenor_months)
        if key not in best:
            added += 1
            best[key] = p
        elif p.observed_at > best[key].observed_at:
            best[key] = p
    rows = sorted(best.values(), key=lambda p: (p.date, p.gpu, int(p.tenor_months)))
    return rows, added


def save_forwards(rows: list[ForwardPoint], path: Path = FORWARD_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FORWARD_FIELDS)
        w.writeheader()
        w.writerows(asdict(p) for p in rows)
    tmp.replace(path)


def sanity_warnings(rows: list[Reading], threshold: float = 0.25) -> list[str]:
    """Day-over-day moves larger than `threshold` (between consecutive stored dates)."""
    warnings = []
    by_gpu: dict[str, list[Reading]] = {}
    for r in rows:
        by_gpu.setdefault(r.gpu, []).append(r)
    for gpu, rs in by_gpu.items():
        rs.sort(key=lambda r: r.date)
        for prev, cur in zip(rs, rs[1:]):
            p, c = float(prev.price_usd_per_hr), float(cur.price_usd_per_hr)
            if p and abs(c - p) / p > threshold:
                warnings.append(f"{gpu} {prev.date} -> {cur.date}: {p:.2f} -> {c:.2f} "
                                f"({(c - p) / p:+.0%})")
    return warnings
