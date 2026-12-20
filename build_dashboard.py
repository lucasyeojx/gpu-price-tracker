"""Build the static dashboard (docs/index.html) from data/prices.csv.

The page is self-contained apart from d3 (loaded from a CDN): the data is embedded,
so it can be opened from disk, emailed, or served by GitHub Pages from /docs.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import sdi

ROOT = Path(__file__).parent
TEMPLATE = ROOT / "dashboard" / "template.html"
OUT = ROOT / "docs" / "index.html"
REPORT = ROOT / "data" / "backfill_report.json"


def _js(obj) -> str:
    # Safe to embed inside <script>: no "</script>" or HTML comment openers survive.
    return json.dumps(obj, separators=(",", ":")).replace("</", "<\\/").replace("<!--", "<\\!--")


def main() -> int:
    rows = sdi.load()
    if not rows:
        print("no data in", sdi.DATA_FILE, file=sys.stderr)
        return 1
    meta = {"built_at": datetime.now(timezone.utc).strftime("%d %b %Y %H:%M UTC")}
    if REPORT.exists():
        rep = json.loads(REPORT.read_text(encoding="utf-8"))
        if rep.get("card_total"):
            meta["card_check"] = (
                f"Where early readings and the daily table overlap, {rep['card_match']} of "
                f"{rep['card_total']} early readings ({rep['card_match'] / rep['card_total']:.0%}) "
                "equal the daily-table value for the inferred date."
            )
    html = TEMPLATE.read_text(encoding="utf-8")
    forwards = [asdict(p) for p in sdi.load_forwards()]
    for marker, value in (("/*__DATA_JSON__*/[]", _js([asdict(r) for r in rows])),
                          ("/*__FORWARD_JSON__*/[]", _js(forwards)),
                          ("/*__META_JSON__*/{}", _js(meta))):
        if marker not in html:
            raise SystemExit(f"marker {marker!r} missing from {TEMPLATE}")
        html = html.replace(marker, value)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    (OUT.parent / ".nojekyll").touch()
    print(f"wrote {OUT.relative_to(ROOT)} with {len(rows)} spot readings and "
          f"{len(forwards)} forward-curve points")
    return 0


if __name__ == "__main__":
    sys.exit(main())
