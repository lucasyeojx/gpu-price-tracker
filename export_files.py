"""Write the downloadable Excel and CSV files in docs/exports (served by GitHub Pages).

silicon_indices.xlsx / .csv    every index side by side: Date, then one column per index
silicon_indices_long.csv       every reading, one per row, with unit, method and source
forward_curves.csv             every forward curve, all tenors (term and implied forward rates)
gpu_spot_forward.xlsx          one sheet per GPU with a public forward curve (H100, A100, B200):
                               Date, Spot Price, Forward Price
<gpu>_spot_forward.csv         the same tables, one CSV per GPU

Forward Price is the implied forward rate at --tenor months from the curve published that
day; it is blank on dates before forward collection started.

    python export_files.py              # 6-month forward (the dashboard's default)
    python export_files.py --tenor 1    # 1-month forward instead
"""
from __future__ import annotations

import argparse
import csv
import shutil
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

import sdi

OUT_DIR = sdi.DATA_FILE.parent.parent / "docs" / "exports"
SPOT_FORWARD_HEADER = ["Date", "Spot Price", "Forward Price"]


def add_sheet(wb: Workbook, title: str, header: list[str], rows: list[list], formats: list[str],
              widths: list[int]) -> None:
    ws = wb.create_sheet(title)
    ws.append(header)
    for row in rows:
        ws.append(row)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row in ws.iter_rows(min_row=2):
        for cell, fmt in zip(row, formats):
            cell.number_format = fmt
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions


def number_format(decimals: int) -> str:
    return "0." + "0" * decimals


def write_csv(name: str, header: list[str], rows: list[list]) -> None:
    with (OUT_DIR / name).open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def export_all(readings: list[sdi.Reading]) -> None:
    prices = {(r.date, r.index): r.price for r in readings}
    days = sorted({r.date for r in readings})
    header = ["Date"] + [f"{ix.name} ({ix.unit})" for ix in sdi.INDICES.values()]
    write_csv("silicon_indices.csv", header,
              [[d] + [prices.get((d, s), "") for s in sdi.INDICES] for d in days])

    wb = Workbook()
    wb.remove(wb.active)
    n = len(sdi.INDICES)
    add_sheet(wb, "All indices", header,
              [[date.fromisoformat(d)] + [float(p) if (p := prices.get((d, s))) else None for s in sdi.INDICES]
               for d in days],
              ["yyyy-mm-dd"] + [number_format(ix.decimals) for ix in sdi.INDICES.values()], [13] + [17] * n)
    wb["All indices"].row_dimensions[1].height = 48
    about = []
    for slug, ix in sdi.INDICES.items():
        mine = [r for r in readings if r.index == slug]
        about.append([ix.name, ix.group, ix.ticker or None, ix.unit, date.fromisoformat(mine[0].date),
                      date.fromisoformat(mine[-1].date), len(mine), float(mine[-1].price), sdi.SITE + ix.page]
                     if mine else [ix.name, ix.group, ix.ticker or None, ix.unit])
    add_sheet(wb, "Index list", ["Index", "Group", "Ticker", "Unit", "First date", "Last date", "Readings",
                                 "Latest", "Source page"], about,
              ["General"] * 4 + ["yyyy-mm-dd"] * 2 + ["0", "General", "General"], [31, 13, 12, 14, 12, 12, 10, 10, 72])
    wb.save(OUT_DIR / "silicon_indices.xlsx")
    shutil.copyfile(sdi.DATA_FILE, OUT_DIR / "silicon_indices_long.csv")
    shutil.copyfile(sdi.FORWARD_FILE, OUT_DIR / "forward_curves.csv")
    print(f"all indices: {len(days)} dates x {n} indices")


def export_spot_forward(readings: list[sdi.Reading], tenor: int) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    forwards = sdi.load_forwards()
    for slug in sdi.FORWARD_GPUS:
        spot = {r.date: r.price for r in readings if r.index == slug}
        fwd = {p.date: p.forward_rate for p in forwards if p.gpu == slug and int(p.tenor_months) == tenor}
        rows = [[d, spot.get(d, ""), fwd.get(d, "")] for d in sorted(spot.keys() | fwd.keys())]
        write_csv(f"{slug}_spot_forward.csv", SPOT_FORWARD_HEADER, rows)
        add_sheet(wb, sdi.INDICES[slug].name, SPOT_FORWARD_HEADER,
                  [[date.fromisoformat(d), float(s) if s else None, float(f) if f else None] for d, s, f in rows],
                  ["yyyy-mm-dd", "0.00", "0.0000"], [13, 13, 15])
        print(f"{slug}: {len(rows)} rows, {tenor}-month forward on {len(fwd)} dates")
    wb.save(OUT_DIR / "gpu_spot_forward.xlsx")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tenor", type=int, default=6, choices=range(0, 7), help="forward tenor in months (default 6)")
    args = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    readings = sdi.load()
    export_all(readings)
    export_spot_forward(readings, args.tenor)


if __name__ == "__main__":
    main()
