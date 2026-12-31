"""Build the SAMPLE input documents used by the tests and demos.

Every value and pay-item number here is INVENTED for testing software. None
of it comes from FDOT or any other agency. Real projects feed in their own
criteria documents and pay-item lists.

Writes:
  criteria/SAMPLE_criteria_table.xlsx        structured table (parsed with no AI)
  criteria/SAMPLE_drainage_criteria.docx     narrative document with a table
  criteria/SAMPLE_drainage_criteria.pdf      the same document as PDF
  criteria/SAMPLE_profile_drafted_from_docx.yaml   the rules an agent would draft from the .docx
  payitems/SAMPLE_pay_items.xlsx / .html     a pay-item list as a file and as a web page
  payitems/SAMPLE_pay_item_map.yaml          the map an agent would draft from the .xlsx
  sample_storm_v2.xml                        a second submittal of the sample network, for diffs
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent
BANNER = "SAMPLE - invented values for testing pipe-qa. Not FDOT. Do not use for design."

COVER = [
    "The minimum cover over reinforced concrete pipe (RCP) shall be 1.0 ft, measured from the finished grade "
    "to the outside top of pipe.",
    "High density polyethylene (HDPE) pipe shall have a minimum cover of 3.0 ft.",
]
SLOPE = [
    "Storm sewers shall be laid at a minimum slope of 0.10 %.",
    "The minimum full-flow velocity shall be 2.5 ft/s.",
    "Use a Manning's n of 0.012 for RCP and for HDPE.",
]
SPACING_INTRO = "The maximum distance between structures depends on pipe diameter:"
SPACING = [("Pipe diameter", "Maximum spacing (ft)"), ("15 in to 18 in", "300"), ("24 in to 36 in", "400"),
           ("42 in and larger", "500")]


def criteria_table(path: Path) -> None:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Criteria"
    ws.append([BANNER])
    ws.append([])
    ws.append(["Rule ID", "Limit", "Value", "Unit", "Materials", "Min Diameter (in)", "Max Diameter (in)", "Reference"])
    rows = [
        ("C1", "Minimum cover", 1.0, "ft", "RCP", None, None, "SAMPLE manual 3.2"),
        ("C2", "Minimum cover", 3.0, "ft", "HDPE", None, None, "SAMPLE manual 3.2"),
        ("C3", "Minimum slope", 0.10, "%", "", None, None, "SAMPLE manual 3.3"),
        ("C4", "Minimum full-flow velocity", 2.5, "ft/s", "", None, None, "SAMPLE manual 3.3"),
        ("C5", "Manning's n", 0.012, "", "RCP, HDPE", None, None, "SAMPLE manual 3.3"),
        ("C6", "Maximum distance between structures", 300, "ft", "", 15, 18, "SAMPLE manual 3.4"),
        ("C7", "Maximum distance between structures", 400, "ft", "", 24, 36, "SAMPLE manual 3.4"),
        ("C8", "Maximum distance between structures", 500, "ft", "", 42, None, "SAMPLE manual 3.4"),
    ]
    for r in rows:
        ws.append(list(r))
    wb.save(path)


def criteria_docx(path: Path) -> None:
    import docx
    d = docx.Document()
    d.add_heading("SAMPLE Project Drainage Design Criteria", 0)
    d.add_paragraph(BANNER)
    d.add_heading("3.2 Pipe Cover", 2)
    for t in COVER:
        d.add_paragraph(t)
    d.add_heading("3.3 Slope and Velocity", 2)
    for t in SLOPE:
        d.add_paragraph(t)
    d.add_heading("3.4 Structure Spacing", 2)
    d.add_paragraph(SPACING_INTRO)
    table = d.add_table(rows=0, cols=2)
    for a, b in SPACING:
        row = table.add_row().cells
        row[0].text, row[1].text = a, b
    d.save(path)


def criteria_pdf(path: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    ss = getSampleStyleSheet()
    story = [Paragraph("SAMPLE Project Drainage Design Criteria", ss["Title"]), Paragraph(BANNER, ss["Normal"]),
             Spacer(1, 8), Paragraph("3.2 Pipe Cover", ss["Heading2"])]
    story += [Paragraph(t, ss["Normal"]) for t in COVER]
    story += [Paragraph("3.3 Slope and Velocity", ss["Heading2"])] + [Paragraph(t, ss["Normal"]) for t in SLOPE]
    story += [Paragraph("3.4 Structure Spacing", ss["Heading2"]), Paragraph(SPACING_INTRO, ss["Normal"]), Spacer(1, 4)]
    t = Table(SPACING)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    story.append(t)
    SimpleDocTemplate(str(path), pagesize=letter).build(story)


DRAFT_PROFILE = """\
# What an agent drafted after reading SAMPLE_drainage_criteria.docx with read_document.
# validate_criteria checks every quote and value against the document before anyone approves it.
name: SAMPLE project criteria (drafted from the Word document)
rules:
- id: R1
  limit: min_cover_ft
  value: 1.0
  unit: ft
  applies_to: {materials: [RCP]}
  citation:
    document: SAMPLE_drainage_criteria.docx
    locator: "section '3.2 Pipe Cover', paragraph 1"
    quote: "The minimum cover over reinforced concrete pipe (RCP) shall be 1.0 ft"
- id: R2
  limit: min_cover_ft
  value: 3.0
  unit: ft
  applies_to: {materials: [HDPE]}
  citation:
    document: SAMPLE_drainage_criteria.docx
    locator: "section '3.2 Pipe Cover', paragraph 2"
    quote: "High density polyethylene (HDPE) pipe shall have a minimum cover of 3.0 ft."
- id: R3
  limit: min_slope_pct
  value: 0.10
  unit: "%"
  citation:
    document: SAMPLE_drainage_criteria.docx
    locator: "section '3.3 Slope and Velocity', paragraph 1"
    quote: "Storm sewers shall be laid at a minimum slope of 0.10 %."
- id: R4
  limit: min_full_flow_velocity_fps
  value: 2.5
  unit: ft/s
  citation:
    document: SAMPLE_drainage_criteria.docx
    locator: "section '3.3 Slope and Velocity', paragraph 2"
    quote: "The minimum full-flow velocity shall be 2.5 ft/s."
- id: R5
  limit: manning_n
  value: 0.012
  unit: ""
  applies_to: {materials: [RCP, HDPE]}
  citation:
    document: SAMPLE_drainage_criteria.docx
    locator: "section '3.3 Slope and Velocity', paragraph 3"
    quote: "Use a Manning's n of 0.012 for RCP and for HDPE."
- id: R6
  limit: max_length_ft
  value: 300
  unit: ft
  applies_to: {min_diam_in: 15, max_diam_in: 18}
  citation:
    document: SAMPLE_drainage_criteria.docx
    locator: "table 1, row 2"
    quote: "15 in to 18 in | 300"
- id: R7
  limit: max_length_ft
  value: 400
  unit: ft
  applies_to: {min_diam_in: 24, max_diam_in: 36}
  citation:
    document: SAMPLE_drainage_criteria.docx
    locator: "table 1, row 3"
    quote: "24 in to 36 in | 400"
- id: R8
  limit: max_length_ft
  value: 500
  unit: ft
  applies_to: {min_diam_in: 42}
  citation:
    document: SAMPLE_drainage_criteria.docx
    locator: "table 1, row 4"
    quote: "42 in and larger | 500"
"""

PAY_ROWS = [("Item", "Description", "Unit"),
            ("990-018-001", 'SAMPLE PIPE, ROUND, 18" (OPTIONAL MATERIAL)', "LF"),
            ("990-024-001", 'SAMPLE PIPE, ROUND, 24" (OPTIONAL MATERIAL)', "LF"),
            ("990-030-001", 'SAMPLE PIPE, ROUND, 30" (OPTIONAL MATERIAL)', "LF"),
            ("990-400-048", 'SAMPLE MANHOLE, 48" DIAMETER', "EA")]

PAY_MAP = """\
# What an agent drafted after reading SAMPLE_pay_items.xlsx with read_pay_items.
# validate_pay_items checks each item number and unit against the source.
name: SAMPLE pay-item map
items:
- item: 990-018-001
  description: 'SAMPLE PIPE, ROUND, 18" (OPTIONAL MATERIAL)'
  unit: LF
  match: {kind: pipe, shape: CircPipe, diam_in: 18}
  citation: {document: SAMPLE_pay_items.xlsx, locator: "sheet 'Pay Items', row 4",
             quote: '990-018-001 | SAMPLE PIPE, ROUND, 18" (OPTIONAL MATERIAL) | LF'}
- item: 990-024-001
  description: 'SAMPLE PIPE, ROUND, 24" (OPTIONAL MATERIAL)'
  unit: LF
  match: {kind: pipe, shape: CircPipe, diam_in: 24}
  citation: {document: SAMPLE_pay_items.xlsx, locator: "sheet 'Pay Items', row 5",
             quote: '990-024-001 | SAMPLE PIPE, ROUND, 24" (OPTIONAL MATERIAL) | LF'}
- item: 990-030-001
  description: 'SAMPLE PIPE, ROUND, 30" (OPTIONAL MATERIAL)'
  unit: LF
  match: {kind: pipe, shape: CircPipe, diam_in: 30}
  citation: {document: SAMPLE_pay_items.xlsx, locator: "sheet 'Pay Items', row 6",
             quote: '990-030-001 | SAMPLE PIPE, ROUND, 30" (OPTIONAL MATERIAL) | LF'}
- item: 990-400-048
  description: 'SAMPLE MANHOLE, 48" DIAMETER'
  unit: EA
  match: {kind: structure, struct_type: circular structure 48 in}
  citation: {document: SAMPLE_pay_items.xlsx, locator: "sheet 'Pay Items', row 7",
             quote: '990-400-048 | SAMPLE MANHOLE, 48" DIAMETER | EA'}
"""


def pay_items(xlsx: Path, html: Path) -> None:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Pay Items"
    ws.append([BANNER])
    ws.append([])
    for r in PAY_ROWS:
        ws.append(list(r))
    wb.save(xlsx)
    rows = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in PAY_ROWS)
    html.write_text(f"<html><head><title>SAMPLE pay items</title></head><body><h1>SAMPLE Pay Item List</h1>"
                    f"<p>{BANNER}</p><table>{rows}</table></body></html>")


def model_v2(path: Path) -> None:
    spec = importlib.util.spec_from_file_location("make_sample", HERE / "make_sample.py")
    ms = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ms)
    structs = {**ms.STRUCTS, "S-4": (950, 200, 0.0), "S-7": (725, 200, 0.0)}
    pipes = {
        "P-1": ("S-1", "S-2", 18, 2.5, 13.49, 12.49),          # lowered for cover
        "P-2": ("S-2", "S-3", 30, 3.5, 12.49, 12.27),          # upsized 24 -> 30, steepened
        "P-3": ("S-3", "S-7", 30, 3.5, 12.27, 11.43),          # upsized, now ends at new S-7
        "P-6": ("S-7", "S-4", 30, 3.5, 11.43, 10.60),          # new pipe from S-7
        "P-4": ("S-5", "S-2", 30, 3.5, 14.00, 12.90),
        "P-5": ("S-6", "S-5", 18, 2.5, 14.50, 14.18, "RCP"),   # invert fixed, HDPE -> RCP
    }
    path.write_text(ms.build(structs=structs, pipes=pipes))


if __name__ == "__main__":
    criteria_table(HERE / "criteria" / "SAMPLE_criteria_table.xlsx")
    criteria_docx(HERE / "criteria" / "SAMPLE_drainage_criteria.docx")
    criteria_pdf(HERE / "criteria" / "SAMPLE_drainage_criteria.pdf")
    (HERE / "criteria" / "SAMPLE_profile_drafted_from_docx.yaml").write_text(DRAFT_PROFILE)
    pay_items(HERE / "payitems" / "SAMPLE_pay_items.xlsx", HERE / "payitems" / "SAMPLE_pay_items.html")
    (HERE / "payitems" / "SAMPLE_pay_item_map.yaml").write_text(PAY_MAP)
    model_v2(HERE / "sample_storm_v2.xml")
    print("wrote sample documents and sample_storm_v2.xml")
