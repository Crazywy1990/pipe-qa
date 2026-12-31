"""Drainage quantity takeoff and bid-item table.

Quantities come only from the model: pipe length grouped by shape, size and
material, and structures counted by type. A pay-item map links each quantity
group to a pay item taken from the engineer's pay-item source (a document or
a web page). The map is checked against that source before a bid table is made:
the item number and unit must appear in the quoted text, and every quantity
group must land in exactly one pay item.

Pipe length is center-to-center of structures as modeled (the LandXML length
when present). Pay-length conventions differ by agency; check the rule that
applies to your contract.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from .checks import pipe_geometry
from .documents import Document, find, norm
from .landxml import LandXMLModel, Pipe, Structure

PIPE_UNITS = {"LF", "FT", "LFT", "M"}
STRUCT_UNITS = {"EA", "EACH"}
# FDOT-style pay item numbers: 430-174-124, 425-1-521, 0430175118
ITEM_PATTERN = r"\b(?:\d{3,4}-\d{1,3}(?:-\d{1,3})?|0\d{9})\b"


@dataclass
class QtyGroup:
    key: str  # stable id, e.g. "pipe|CircPipe|18|RCP" or "structure|circular structure 48 in"
    kind: str  # "pipe" or "structure"
    label: str
    unit: str  # LF or EA
    quantity: float
    elements: list[str] = field(default_factory=list)
    shape: str | None = None
    diam_in: float | None = None
    material: str | None = None
    struct_type: str | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["quantity"] = round(self.quantity, 2)
        return d


def pipe_key(p: Pipe) -> tuple[str, str]:
    d = "?" if p.diam_in is None else f"{p.diam_in:g}"
    mat = p.material or "material not given"
    shape = {"CircPipe": "round", "ElliPipe": "elliptical", "EggPipe": "egg", "RectPipe": "box"}.get(p.shape, p.shape)
    return f"pipe|{p.shape}|{d}|{(p.material or '').upper()}", f'{d}" {shape} pipe, {mat}'


def struct_key(s: Structure) -> tuple[str, str]:
    return f"structure|{s.type_label.lower()}", s.type_label


def pipe_length(net, p: Pipe) -> float:
    g = pipe_geometry(net, p)
    if g is not None:
        return g["length"]
    return p.length_attr_ft or 0.0


def quantities(model: LandXMLModel, network: str | None = None) -> list[QtyGroup]:
    nets = [model.networks[network]] if network else list(model.networks.values())
    groups: dict[str, QtyGroup] = {}
    for net in nets:
        for p in net.pipes.values():
            k, label = pipe_key(p)
            g = groups.setdefault(k, QtyGroup(k, "pipe", label, "LF", 0.0, [], p.shape, p.diam_in, p.material))
            g.quantity += pipe_length(net, p)
            g.elements.append(p.name)
        for s in net.structures.values():
            k, label = struct_key(s)
            g = groups.setdefault(k, QtyGroup(k, "structure", label, "EA", 0.0, [], struct_type=s.type_label))
            g.quantity += 1
            g.elements.append(s.name)
    return sorted(groups.values(), key=lambda g: (g.kind, g.diam_in or 0, g.label))


# ---------------------------------------------------------------- pay items

def pay_item_candidates(doc: Document, pattern: str = ITEM_PATTERN) -> list[dict]:
    """Rows/lines in a pay-item source that contain something shaped like an item number."""
    out = []
    for c in doc.chunks:
        for m in re.finditer(pattern, c.text):
            unit = next((u for u in re.findall(r"\b([A-Z]{2,4})\b", c.text) if u in PIPE_UNITS | STRUCT_UNITS
                         | {"SY", "CY", "LS", "TN", "GAL"}), None)
            out.append({"item": m.group(0), "text": c.text, "locator": c.locator, "unit": unit})
    return out


@dataclass
class PayItem:
    item: str
    description: str
    unit: str
    match: dict
    citation: dict

    def matches(self, g: QtyGroup) -> bool:
        m = self.match
        if m.get("kind") and m["kind"] != g.kind:
            return False
        if g.kind == "pipe":
            if "diam_in" in m and (g.diam_in is None or abs(float(m["diam_in"]) - g.diam_in) > 1e-6):
                return False
            if "shape" in m and m["shape"] != g.shape:
                return False
            mats = m.get("materials")
            if mats:
                mats = [mats] if isinstance(mats, str) else mats
                mats = [x for x in mats if str(x).strip().lower() not in ("any", "*", "all", "")]
            if mats:
                if not g.material or g.material.upper() not in {x.upper() for x in mats}:
                    return False
        else:
            t = m.get("struct_type")
            if t and norm(t) != norm(g.struct_type or ""):
                return False
        return True


def load_pay_map(text_or_path: str) -> tuple[str, list[PayItem]]:
    p = Path(text_or_path)
    raw = p.read_text() if len(text_or_path) < 400 and "\n" not in text_or_path and p.is_file() else text_or_path
    data = yaml.safe_load(raw) or {}
    if "items" not in data:
        raise ValueError("A pay-item map needs an 'items' list")
    items = []
    for i, d in enumerate(data["items"], 1):
        for k in ("item", "unit", "match", "citation"):
            if k not in d:
                raise ValueError(f"pay item #{i}: missing '{k}'")
        items.append(PayItem(str(d["item"]), str(d.get("description", "")), str(d["unit"]).upper(),
                             dict(d["match"]), dict(d["citation"])))
    return str(data.get("name", "pay-item map")), items


def validate_pay_map(items: list[PayItem], documents: list[Document], groups: list[QtyGroup]) -> dict:
    by_name = {d.name: d for d in documents}
    problems, report = [], []
    for it in items:
        notes = []
        cit = it.citation
        doc = by_name.get(cit.get("document", ""))
        quote = str(cit.get("quote", ""))
        basis = "source"
        if cit.get("type") == "engineer":
            basis = "engineer"
            if not cit.get("provided_by"):
                notes.append("engineer-provided item without provided_by")
        elif doc is None:
            notes.append(f"cited source '{cit.get('document')}' was not supplied")
        elif not quote:
            notes.append("no quote from the pay-item source")
        else:
            if not find(doc, quote, cit.get("locator") or None):
                anywhere = find(doc, quote)
                notes.append(f"quote found at '{anywhere[0].locator}', not '{cit.get('locator')}'" if anywhere
                             else "quote not found in the pay-item source")
            if norm(it.item) not in norm(quote):
                notes.append(f"item number {it.item} is not in the quote")
            if not re.search(rf"\b{re.escape(it.unit)}\b", quote, re.I):
                notes.append(f"unit {it.unit} is not in the quote")
        kind = it.match.get("kind")
        if kind == "pipe" and it.unit not in PIPE_UNITS:
            notes.append(f"unit {it.unit} doesn't fit pipe length")
        if kind == "structure" and it.unit not in STRUCT_UNITS:
            notes.append(f"unit {it.unit} doesn't fit a structure count")
        hits = [g.key for g in groups if it.matches(g)]
        if not hits:
            notes.append("matches no quantity in this model (check size, material or structure type)")
        report.append({"item": it.item, "unit": it.unit, "matches": hits, "notes": notes,
                       "basis": "engineer-provided" if basis == "engineer" else "found in pay-item source"})
        problems += [f"{it.item}: {n}" for n in notes if not n.startswith("matches no quantity")]
    owners: dict[str, list[str]] = {}
    for it in items:
        for g in groups:
            if it.matches(g):
                owners.setdefault(g.key, []).append(it.item)
    for k, its in owners.items():
        if len(its) > 1:
            problems.append(f"quantity group '{k}' matches several pay items: {its}")
    unmapped = [g.to_dict() for g in groups if g.key not in owners]
    engineer = [r["item"] for r in report if r["basis"] == "engineer-provided"]
    return {"ok": not problems, "items": report, "problems": problems, "unmapped": unmapped,
            "engineer_provided": engineer}


def basis_text(cit: dict) -> str:
    if cit.get("type") == "engineer":
        extra = f"; {cit['note']}" if cit.get("note") else ""
        lib = f", library {cit['library_entry']}" if cit.get("library_entry") else ""
        return f"ENGINEER-PROVIDED by {cit.get('provided_by')} {str(cit.get('provided_at', ''))[:10]}{lib}{extra}"
    return f"{cit.get('document')}, {cit.get('locator', '')}"


def bid_table(groups: list[QtyGroup], items: list[PayItem]) -> list[dict]:
    rows = []
    for it in items:
        gs = [g for g in groups if it.matches(g)]
        if not gs:
            continue
        q = sum(g.quantity for g in gs)
        rows.append({"item": it.item, "description": it.description, "unit": it.unit,
                     "quantity": round(q) if it.unit in PIPE_UNITS else int(round(q)),
                     "quantity_exact": round(q, 2),
                     "elements": sorted(e for g in gs for e in g.elements),
                     "source": basis_text(it.citation)})
    return rows


def write_bid_xlsx(rows: list[dict], groups: list[QtyGroup], unmapped: list[dict], meta: dict, path: str | Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Bid Items"
    head = PatternFill("solid", fgColor="1F3A5F")
    ws.append(["Pay Item", "Description", "Unit", "Quantity", "Exact", "Model elements", "Basis"])
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), head
    for r in rows:
        ws.append([r["item"], r["description"], r["unit"], r["quantity"], r["quantity_exact"],
                   ", ".join(r["elements"]), r["source"]])
        ws.cell(ws.max_row, 6).alignment = Alignment(wrap_text=True, vertical="top")
        if r["source"].startswith("ENGINEER-PROVIDED"):
            for cell in ws[ws.max_row]:
                cell.fill = PatternFill("solid", fgColor="FFF6D6")
    for col, w in zip("ABCDEFG", (14, 44, 7, 10, 10, 30, 38)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"

    q = wb.create_sheet("Quantities")
    q.append(["Kind", "Group", "Unit", "Quantity", "Elements"])
    for c in q[1]:
        c.font = Font(bold=True)
    for g in groups:
        q.append([g.kind, g.label, g.unit, round(g.quantity, 2), ", ".join(g.elements)])
    for col, w in zip("ABCDE", (10, 40, 6, 10, 40)):
        q.column_dimensions[col].width = w

    if unmapped:
        u = wb.create_sheet("Not Mapped")
        u.append(["Group", "Unit", "Quantity", "Elements"])
        for g in unmapped:
            u.append([g["label"], g["unit"], g["quantity"], ", ".join(g["elements"])])

    n = wb.create_sheet("Notes")
    for k, v in meta.items():
        n.append([k, v])
    n.append(["pipe length", "Center-to-center of structures as modeled. Apply your agency's pay-length rule."])
    n.column_dimensions["A"].width = 22
    n.column_dimensions["B"].width = 100
    wb.save(path)
