"""Write QA results to Excel, CSV or JSON."""
from __future__ import annotations

import csv
import json
from pathlib import Path

from .checks import CHECKS, Finding

COLUMNS = ["severity", "check", "network", "element_type", "element", "message",
           "value", "limit", "unit", "distance_along_ft", "easting", "northing"]


def to_json(result: dict) -> str:
    return json.dumps({"summary": result["summary"],
                       "findings": [f.to_dict() for f in result["findings"]]}, indent=2)


def write_csv(result: dict, path: str | Path) -> None:
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for f in result["findings"]:
            w.writerow(f.to_dict())


def write_xlsx(result: dict, path: str | Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Findings"
    head_fill = PatternFill("solid", fgColor="1F3A5F")
    fills = {"error": PatternFill("solid", fgColor="FDECEC"), "warning": PatternFill("solid", fgColor="FFF6D6")}
    ws.append([c.replace("_", " ").title() for c in COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head_fill
    for f in result["findings"]:
        d = f.to_dict()
        ws.append([d[c] for c in COLUMNS])
        for cell in ws[ws.max_row]:
            cell.fill = fills.get(f.severity, PatternFill())
            cell.alignment = Alignment(vertical="top", wrap_text=cell.column == 6)
    widths = [9, 15, 12, 11, 10, 70, 9, 9, 6, 12, 13, 13]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    s = wb.create_sheet("Summary")
    for k, v in result["summary"].items():
        s.append([k.replace("_", " "), ", ".join(v) if isinstance(v, list) else v])
    s.column_dimensions["A"].width = 22
    s.column_dimensions["B"].width = 70

    r = wb.create_sheet("Rules")
    r.append(["Check", "Severity", "Rule"])
    for cell in r[1]:
        cell.font = Font(bold=True)
    for code, meta in CHECKS.items():
        r.append([code, meta["severity"], meta["rule"]])
        r.cell(r.max_row, 3).alignment = Alignment(wrap_text=True, vertical="top")
    r.column_dimensions["A"].width = 18
    r.column_dimensions["B"].width = 10
    r.column_dimensions["C"].width = 100
    wb.save(path)


def console_table(result: dict) -> str:
    s = result["summary"]
    lines = [f"Checked {s['pipes_checked']} pipes and {s['structures_checked']} structures in "
             f"{', '.join(s['networks_checked'])}; cover from {s['cover_basis']}.",
             f"Criteria: {s['criteria_source']}",
             f"{s['errors']} error(s), {s['warnings']} warning(s)", ""]
    for f in result["findings"]:
        f: Finding
        lines.append(f"  [{f.severity.upper():7}] {f.check:15} {f.element_type} {f.element}: {f.message}")
    return "\n".join(lines)
