"""MCP server: drainage quantities, bid-item table and version comparison.

Tools: quantities, read_pay_items, validate_pay_items, compare_versions
(read-only) and bid_table, which can also write the table to a NEW Excel file.

Run:  python -m pipeqa.qto_server
"""
from __future__ import annotations

from . import landxml
from .checks import load_criteria
from .diff import compare, summary_text
from pathlib import Path

from . import paylib
from .mcp_common import (DATA_NOT_INSTRUCTIONS, READS_WEB, READ_ONLY, WRITES_NEW_FILE, Context, Server, ToolError,
                         ask_engineer, clear_errors, clear_errors_async, inside_root, read_source, resolve,
                         resolve_new, text_or_file)
from .qto import bid_table as _bid_table
from .qto import load_pay_map, pay_item_candidates, quantities as _quantities, validate_pay_map, write_bid_xlsx

server = Server(
    name="pipe-qa-quantities",
    instructions=(
        "Drainage quantities (pipe LF by size and material, structures by type) from a LandXML model. To make a bid "
        "table, read the engineer's pay-item source (document or link) with read_pay_items, then draft a pay-item "
        "map in YAML: items with item, description, unit, match {kind: pipe|structure, shape, diam_in, materials, "
        "struct_type} and citation {document, locator, quote} copied word for word from read_pay_items. Never invent "
        "an item number. Call validate_pay_items and fix every problem; list any unmapped quantities for the "
        "engineer. Before drafting a map, call suggest_pay_items to reuse items the engineer supplied on earlier "
        "projects. If a quantity still has no pay item in the source or the library, ask the engineer for the item "
        "number, description and unit; then call remember_pay_item (the engineer confirms it) and add the returned "
        "entry to the map. Never guess an item number. Tell the engineer which bid items are engineer-provided. "
        "To explain why quantities changed between submittals, call compare_versions and explain only from "
        "its 'because' entries, naming the elements. " + DATA_NOT_INSTRUCTIONS
    ),
)


@server.tool(annotations=READ_ONLY)
@clear_errors
def quantities(path: str, network: str | None = None) -> list[dict]:
    """Pipe length (LF, center-to-center as modeled) by shape, size and material, and structures (EA) by type."""
    return [g.to_dict() for g in _quantities(landxml.load(resolve(path)), network)]


@server.tool(annotations=READS_WEB)
@clear_errors
def read_pay_items(source: str, include_all_rows: bool = False) -> dict:
    """Read a pay-item source (PDF, Word, Excel, CSV, web page, or link) and list every line that contains an
    FDOT-style item number (e.g. 430-174-124), with its unit and locator."""
    doc = read_source(source)
    out = {"name": doc.name, "source": doc.source, "warnings": doc.warnings,
           "candidates": pay_item_candidates(doc)}
    if include_all_rows:
        out["chunks"] = doc.to_dict(1500)["chunks"]
    return out


@server.tool(annotations=READS_WEB)
@clear_errors
def validate_pay_items(map_yaml: str, sources: list[str], model_path: str, network: str | None = None) -> dict:
    """Check a drafted pay-item map: each item number and unit must be in the quoted source text at the cited
    place, units must fit (LF for pipe, EA for structures), and each quantity must map to exactly one item."""
    _, items = load_pay_map(text_or_file(map_yaml))
    model = landxml.load(resolve(model_path))
    return validate_pay_map(items, [read_source(s) for s in sources], _quantities(model, network))


@server.tool(annotations=WRITES_NEW_FILE)
@clear_errors
def bid_table(model_path: str, map_yaml: str, sources: list[str], out_path: str | None = None,
              network: str | None = None) -> dict:
    """Bid-item table from the model and a validated pay-item map. With out_path, also writes a NEW Excel file
    (Bid Items, Quantities, Not Mapped, Notes)."""
    model = landxml.load(resolve(model_path))
    name, items = load_pay_map(text_or_file(map_yaml))
    docs = [read_source(s) for s in sources]
    groups = _quantities(model, network)
    v = validate_pay_map(items, docs, groups)
    if not v["ok"]:
        raise ToolError("The pay-item map has problems; fix them first:\n- " + "\n- ".join(v["problems"]))
    rows = _bid_table(groups, items)
    out = {"rows": rows, "unmapped": v["unmapped"], "map": name}
    if out_path:
        p = resolve_new(out_path)
        write_bid_xlsx(rows, groups, v["unmapped"], {"model": str(model.path), "pay-item map": name,
                                                      "pay-item sources": ", ".join(d.source for d in docs)}, p)
        out["written"] = str(p)
    return out


@server.tool(annotations=READS_WEB)
@clear_errors
def compare_versions(path_a: str, path_b: str, map_yaml: str | None = None, sources: list[str] | None = None,
                     criteria_path: str | None = None, network: str | None = None) -> dict:
    """Compare two submittals of the model. Every quantity change is broken into the elements that caused it
    (added, removed, resized, re-routed, length or material changed) and the parts add up to the total; with a
    pay-item map the changes are also given per pay item. Also lists QA findings resolved and new."""
    a, b = landxml.load(resolve(path_a)), landxml.load(resolve(path_b))
    items = None
    if map_yaml:
        _, items = load_pay_map(text_or_file(map_yaml))
    crit = load_criteria(resolve(criteria_path) if criteria_path else None)
    d = compare(a, b, network, items, crit)
    d["summary_text"] = summary_text(d)
    return d


def _library(library_path: str | None) -> paylib.Library:
    p = Path(library_path).expanduser().resolve() if library_path else paylib.default_path()
    inside_root(p)
    return paylib.load(p)


@server.tool(annotations=READS_WEB)
@clear_errors
def suggest_pay_items(model_path: str, catalog: str, map_yaml: str | None = None, sources: list[str] | None = None,
                      library_path: str | None = None, network: str | None = None) -> dict:
    """Pay items from the pay-item library (items the engineer supplied before) for quantities the current map
    doesn't cover. Each suggestion is cited to a supplied pay-item source if its number appears there, otherwise
    marked engineer-provided. catalog is the agency list, e.g. 'FDOT'; entries from other catalogs are never used."""
    model = landxml.load(resolve(model_path))
    mapped = load_pay_map(text_or_file(map_yaml))[1] if map_yaml else []
    docs = [read_source(s) for s in (sources or [])]
    return paylib.suggest(_quantities(model, network), _library(library_path), catalog, docs, mapped)


@server.tool(annotations=WRITES_NEW_FILE)
@clear_errors_async
async def remember_pay_item(catalog: str, item: str, description: str, unit: str, kind: str, ctx: Context,
                            diam_in: float | None = None, shape: str | None = None,
                            materials: list[str] | None = None, struct_type: str | None = None, note: str = "",
                            provided_by: str | None = None, library_path: str | None = None) -> dict:
    """Save a pay item the engineer supplied (because the pay-item source didn't have one) to the pay-item
    library, so later bids can reuse it. The engineer is asked to confirm before it is saved. Returns the
    map entry to add to the current pay-item map."""
    lib = _library(library_path)
    match = {"kind": kind, "shape": shape, "diam_in": diam_in, "materials": materials or [], "struct_type": struct_type}
    problems = paylib.validate_entry(item, unit, match, catalog)
    if problems:
        raise ToolError("Not saved: " + "; ".join(problems))
    what = (f'{diam_in:g}" {shape or "pipe"}, ' + ("/".join(materials) if materials else "any material")
            if kind == "pipe" else struct_type)
    note_line = f"\nNote: {note}" if note else ""
    msg = (f"Save pay item {item} ({description}, {unit}) for {what} in the {catalog} pay-item library?\n"
           f"Later bids will use it without asking.{note_line}")
    name, method = await ask_engineer(ctx, msg, provided_by)
    if name is None:
        return {"saved": False, "reason": f"The engineer did not approve ({method}). Nothing was saved."}
    e = paylib.remember(lib, catalog, item, description, unit, match, name, method, note)
    pi = e.as_pay_item()
    return {"saved": True, "library": str(lib.path), "entry": e.id, "provided_by": name,
            "map_entry": {"item": pi.item, "description": pi.description, "unit": pi.unit, "match": pi.match,
                          "citation": pi.citation}}


@server.tool(annotations=READ_ONLY)
@clear_errors
def list_pay_library(catalog: str | None = None, library_path: str | None = None) -> dict:
    """Items in the pay-item library, with who supplied them and when. Superseded entries are shown but not used."""
    lib = _library(library_path)
    rows = [e.__dict__ for e in lib.entries if catalog is None or e.catalog.upper() == catalog.upper()]
    return {"library": str(lib.path), "entries": rows}


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
