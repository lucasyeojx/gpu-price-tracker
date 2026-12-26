"""Export spot and forward prices per GPU: one Excel workbook with a sheet per GPU, plus one CSV per GPU.

Each sheet / CSV has three columns: Date, Spot Price, Forward Price (USD per GPU-hour).
Spot Price is the daily index reading from data/prices.csv. Forward Price is the implied
forward rate at --tenor months from the curve published that day (data/forwards.csv);
it is blank on dates before forward collection started.

    python export_by_gpu.py              # 6-month forward (the dashboard's default)
    python export_by_gpu.py --tenor 1    # 1-month forward instead
"""
from __future__ import annotations

import argparse
import csv
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).parent
PRICES = ROOT / "data" / "prices.csv"
FORWARDS = ROOT / "data" / "forwards.csv"
OUT_DIR = ROOT / "docs" / "exports"  # under docs/ so GitHub Pages serves them
GPUS = ["h100", "a100", "b200"]
HEADER = ["Date", "Spot Price", "Forward Price"]


def read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def build_series(tenor: int) -> dict[str, list[tuple[date, float | None, float | None]]]:
    spot: dict[str, dict[str, float]] = {g: {} for g in GPUS}
    for r in read_rows(PRICES):
        if r["gpu"] in spot:
            spot[r["gpu"]][r["date"]] = float(r["price_usd_per_hr"])
    fwd: dict[str, dict[str, float]] = {g: {} for g in GPUS}
    for r in read_rows(FORWARDS):
        if r["gpu"] in fwd and int(r["tenor_months"]) == tenor:
            fwd[r["gpu"]][r["date"]] = float(r["forward_rate"])
    out = {}
    for g in GPUS:
        days = sorted(set(spot[g]) | set(fwd[g]))
        out[g] = [(date.fromisoformat(d), spot[g].get(d), fwd[g].get(d)) for d in days]
    return out


def write_csv(path: Path, rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(HEADER)
        for d, s, fw in rows:
            w.writerow([d.isoformat(), "" if s is None else f"{s:.2f}", "" if fw is None else f"{fw:.4f}"])


def write_xlsx(path: Path, series) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    for g in GPUS:
        ws = wb.create_sheet(g.upper())
        ws.append(HEADER)
        for d, s, fw in series[g]:
            ws.append([d, s, fw])
        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal="center")
        for row in ws.iter_rows(min_row=2):
            row[0].number_format = "yyyy-mm-dd"
            row[1].number_format = "0.00"
            row[2].number_format = "0.0000"
        for i, width in enumerate([13, 13, 15], start=1):
            ws.column_dimensions[get_column_letter(i)].width = width
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
    wb.save(path)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tenor", type=int, default=6, choices=range(0, 7), help="forward tenor in months (default 6)")
    args = ap.parse_args()

    series = build_series(args.tenor)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    write_xlsx(OUT_DIR / "gpu_spot_forward.xlsx", series)
    for g in GPUS:
        write_csv(OUT_DIR / f"{g}_spot_forward.csv", series[g])
        n_fwd = sum(1 for _, _, f in series[g] if f is not None)
        first, last = series[g][0][0], series[g][-1][0]
        print(f"{g}: {len(series[g])} rows {first}..{last}, forward ({args.tenor}M) on {n_fwd} date(s)")
    print(f"wrote docs/exports/gpu_spot_forward.xlsx and 3 CSVs")


if __name__ == "__main__":
    main()
