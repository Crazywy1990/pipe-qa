"""MCP server exposing the QA checker and fix proposals to AI agents.

Read-only tools: open_model, list_pipes, list_structures, run_qa,
explain_check, propose_fixes. One write tool: apply_fixes, which

  * writes a NEW LandXML file plus a change log (never edits the source),
  * asks the engineer directly, through the MCP client, to approve the exact
    change list before writing (MCP elicitation), so the agent cannot approve
    its own changes,
  * refuses when the client cannot ask the engineer, unless
    PIPEQA_ALLOW_UNCONFIRMED=1 is set; then the agent-supplied approver name is
    recorded as unconfirmed.

Set PIPEQA_ROOT to a folder to limit which files the agent may read or write.
Run:  python -m pipeqa.mcp_server     (stdio transport)
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from . import fixes, landxml
from . import verify as _verify
from .checks import CHECKS, load_criteria, pipe_geometry, run_checks
from .criteria_profile import Profile
from .mcp_common import (READ_ONLY, WRITES_NEW_FILE, Context, Server, ToolError, ask_engineer, clear_errors,
                         clear_errors_async, resolve, resolve_new)

server = Server(
    name="pipe-qa",
    instructions=(
        "QA checks and fix proposals for storm pipe networks exported from Civil 3D or OpenRoads as LandXML. "
        "Call open_model, then run_qa. When you report a finding, quote its check code and the rule from "
        "explain_check, with the element name and value. To fix findings, call propose_fixes and show the engineer "
        "each proposal: its changes, what it resolves, what it introduces, and its notes. Present every "
        "'engineering decision' proposal with its alternatives; never choose between design options yourself. "
        "Only call apply_fixes with proposal IDs the engineer picked in this conversation. After applying, run_qa "
        "on the new file and report what remains. The designer then makes the changes in CAD and re-exports; call "
        "verify_changes with the change log, the original export and the re-export, and report any approved change "
        "not made and every other change for the engineer to review. Never state that a design is acceptable: the checks cover only "
        "the listed rules, and the engineer of record decides."
    ),
)

_cache: dict[tuple[str, float], landxml.LandXMLModel] = {}


def _network(model: landxml.LandXMLModel, name: str):
    if name not in model.networks:
        raise KeyError(f"No pipe network named '{name}'. Networks: {list(model.networks)}")
    return model.networks[name]


def _model(path: str) -> landxml.LandXMLModel:
    p = resolve(path)
    key = (str(p), p.stat().st_mtime)
    if key not in _cache:
        _cache.clear()
        _cache[key] = landxml.load(p)
    return _cache[key]


@server.tool(annotations=READ_ONLY)
@clear_errors
def open_model(path: str) -> dict:
    """Open a LandXML file and list its pipe networks and surfaces. Units are reported in feet and inches."""
    return _model(path).summary()


@server.tool(annotations=READ_ONLY)
@clear_errors
def list_pipes(path: str, network: str) -> list[dict]:
    """List the pipes in one network with size, inverts, length and slope."""
    net = _network(_model(path), network)
    rows = []
    for p in net.pipes.values():
        g = pipe_geometry(net, p)
        rows.append({
            "name": p.name, "from": p.start, "to": p.end,
            "diameter_in": None if p.diam_in is None else round(p.diam_in, 1),
            "invert_up": None if g is None else round(g["inv_up"], 2),
            "invert_down": None if g is None else round(g["inv_down"], 2),
            "length_ft": None if g is None else round(g["length"], 1),
            "slope_pct": None if g is None else round(g["slope"] * 100, 3),
        })
    return rows


@server.tool(annotations=READ_ONLY)
@clear_errors
def list_structures(path: str, network: str) -> list[dict]:
    """List the structures in one network with rim, sump and the inverts of connected pipes."""
    net = _network(_model(path), network)
    return [{"name": s.name, "easting": round(s.x, 2), "northing": round(s.y, 2),
             "rim": None if s.rim is None else round(s.rim, 2),
             "sump": None if s.sump is None else round(s.sump, 2),
             "inverts": [{"pipe": i.pipe, "elev": round(i.elev, 2), "flow": i.flow_dir} for i in s.inverts]}
            for s in net.structures.values()]


@server.tool(annotations=READ_ONLY)
@clear_errors
def run_qa(path: str, network: str | None = None, surface: str | None = None,
           criteria_path: str | None = None) -> dict:
    """Run the deterministic QA checks. Returns a summary and a list of findings (check code, element,
    value, limit). Leave criteria_path empty to use the built-in example limits."""
    crit = load_criteria(resolve(criteria_path) if criteria_path else None)
    result = run_checks(_model(path), crit, network, surface)
    return {"summary": result["summary"], "findings": [f.to_dict() for f in result["findings"]]}


@server.tool(annotations=READ_ONLY)
@clear_errors
def explain_check(code: str, criteria_path: str | None = None) -> dict:
    """Explain what a check code means and the limit(s) it uses, with their sources, so a finding can be
    cited correctly. With a criteria profile, lists every rule for that check and what it applies to."""
    code = code.upper()
    if code not in CHECKS:
        return {"error": f"Unknown check '{code}'", "known_checks": list(CHECKS)}
    crit = load_criteria(resolve(criteria_path) if criteria_path else None)
    meta = CHECKS[code]
    out = {"code": code, "severity": meta["severity"], "rule": meta["rule"], "criteria_source": crit.source}
    if isinstance(crit, Profile):
        out["rules"] = [{"id": r.id, "limit": r.limit, "value": r.value, "unit": r.unit,
                         "applies_to": r.conditions(), "citation": r.citation.short(), "quote": r.citation.quote}
                        for r in crit.rules if r.limit in meta["criteria"]]
    else:
        d = asdict(crit)
        out["limits"] = {k: (d["max_length_by_diameter"] if k == "max_length_ft" else d[k]) for k in meta["criteria"]}
    return out


@server.tool(annotations=READ_ONLY)
@clear_errors
def propose_fixes(path: str, network: str | None = None, surface: str | None = None,
                  criteria_path: str | None = None) -> dict:
    """Propose a concrete fix for each QA finding. Each proposal lists the exact changes (old -> new),
    whether it is 'mechanical' or an 'engineering decision', notes and alternatives, and a what-if QA result
    (errors/warnings after, findings it resolves, findings it introduces). Nothing is written."""
    crit = load_criteria(resolve(criteria_path) if criteria_path else None)
    plan = fixes.propose_fixes(_model(path), crit, network, surface)
    return {"source": plan["source"], "qa_summary": plan["qa_summary"],
            "proposals": [p.to_dict() for p in plan["proposals"]]}


@server.tool(annotations=WRITES_NEW_FILE)
@clear_errors_async
async def apply_fixes(path: str, fix_ids: list[str], out_path: str, ctx: Context,
                      approved_by: str | None = None, note: str = "", network: str | None = None,
                      surface: str | None = None, criteria_path: str | None = None) -> dict:
    """Write the chosen proposals to a NEW LandXML file (the source is never changed) and a
    <out_path>.changes.json log. The engineer is asked to approve the exact change list in the client
    before anything is written. Returns the QA result on the new file."""
    model = _model(path)
    out = resolve_new(out_path)
    crit = load_criteria(resolve(criteria_path) if criteria_path else None)
    pa = fixes.plan_apply(model, fix_ids, out, crit, network, surface)
    listing = "\n".join(f"  - {c.describe()}" for c in pa["changes"])
    message = (f"pipe-qa wants to write {out.name} with {len(pa['changes'])} change(s) from "
               f"{', '.join(fix_ids)}:\n{listing}\nThe source file {Path(path).name} will not be modified.")
    name, method = await ask_engineer(ctx, message, approved_by)
    if name is None:
        return {"applied": False, "reason": f"The engineer did not approve ({method}). Nothing was written."}
    log = fixes.apply_fixes(model, fix_ids, out, name, crit, network, surface, note, approval_method=method)
    return {"applied": True, **log}


@server.tool(annotations=WRITES_NEW_FILE)
@clear_errors
def verify_changes(change_log_path: str, export_path: str, before_path: str | None = None,
                   criteria_path: str | None = None, tolerance_ft: float = 0.005,
                   network: str | None = None, surface: str | None = None, out_path: str | None = None) -> dict:
    """After the designer makes the approved changes in CAD and re-exports LandXML: check that the 'before' file
    is the one the change log was made from, that every approved change is in the re-export (made / not made /
    different value / missing), list every other change for the engineer to review, and run QA on the re-export.
    before_path defaults to the source file named in the change log. With out_path, also writes the result to a
    NEW .json file as a verification record."""
    log = _verify.load_log(resolve(change_log_path))
    before = landxml.load(resolve(before_path or log["source_file"]))
    after = landxml.load(resolve(export_path))
    crit = load_criteria(resolve(criteria_path) if criteria_path else None)
    r = _verify.verify(log, before, after, crit, tolerance_ft, network, surface)
    r["summary_text"] = _verify.summary_text(r)
    if out_path:
        o = resolve_new(out_path)
        import json as _json
        o.write_text(_json.dumps(r, indent=2, default=str))
        r["written"] = str(o)
    return r


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
