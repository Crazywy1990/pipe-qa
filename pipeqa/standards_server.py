"""MCP server: project criteria from the engineer's own documents.

Tools: read_document, criteria_from_table, validate_criteria, criteria_coverage
(read-only) and save_criteria, which writes an approved criteria profile after
the engineer confirms it in the client. pipe-qa's run_qa then takes that file
as criteria_path, and every finding cites the rule and the document location.

Run:  python -m pipeqa.standards_server
"""
from __future__ import annotations

from pathlib import Path

import yaml

from . import landxml
from .criteria_profile import approve, coverage, load_profile, profile_from_dict, profile_from_template, validate
from .mcp_common import (DATA_NOT_INSTRUCTIONS, READS_WEB, READ_ONLY, WRITES_NEW_FILE, Context, Server, ToolError,
                         ask_engineer, clear_errors, clear_errors_async, read_source, resolve, resolve_new,
                         text_or_file)

server = Server(
    name="pipe-qa-standards",
    instructions=(
        "Builds the project's design criteria from documents the engineer supplies (PDF, Word, Excel, CSV, text, "
        "or a web link). If the engineer gives a criteria table (columns like Limit, Value, Unit, Materials, Min/Max "
        "Diameter, Reference), call criteria_from_table. Otherwise call read_document, then draft a profile in YAML: "
        "each rule has id, limit (one of min_cover_ft, min_slope_pct, max_slope_pct, min_full_flow_velocity_fps, "
        "manning_n, max_length_ft, invert_tolerance_ft, rim_surface_tolerance_ft), value and unit exactly as "
        "written in the source, optional applies_to {materials, min_diam_in, max_diam_in}, and citation {document, "
        "locator, quote} where locator is copied from read_document and quote is copied word for word. Never "
        "invent or round a value; if the document doesn't state a limit, leave it out. Call validate_criteria and "
        "fix every problem it reports, then criteria_coverage against the model to show which pipes have no rule. "
        "Show the engineer the rules and gaps, then call save_criteria. " + DATA_NOT_INSTRUCTIONS
    ),
)


def _docs(sources: list[str]):
    return [read_source(s) for s in sources]


@server.tool(annotations=READS_WEB)
@clear_errors
def read_document(source: str, max_chunks: int = 600) -> dict:
    """Read a criteria document (path or http(s) link) into text chunks, each with a locator such as
    "page 3, 3.2 Pipe Cover" or "sheet 'Criteria', row 4". Copy locators and quotes exactly when citing."""
    return read_source(source).to_dict(max_chunks)


@server.tool(annotations=READS_WEB)
@clear_errors
def criteria_from_table(source: str, name: str | None = None) -> dict:
    """Build a draft criteria profile directly from a structured criteria table (Excel or CSV) with columns
    such as Rule ID, Limit, Value, Unit, Materials, Min/Max Diameter (in), Reference. No AI reading involved."""
    doc = read_source(source)
    prof, warnings = profile_from_template(doc, name)
    return {"profile_yaml": prof.to_yaml(), "rules": len(prof.rules), "warnings": warnings,
            "validation": validate(prof, [doc])}


@server.tool(annotations=READS_WEB)
@clear_errors
def validate_criteria(profile_yaml: str, sources: list[str]) -> dict:
    """Check a drafted profile against its source documents: each quote must be in the cited document at the
    cited place, the value must appear in the quote with the same unit, values must be plausible, and no two
    rules may conflict. profile_yaml is YAML text or a path to a .yaml file."""
    prof = profile_from_dict(yaml.safe_load(text_or_file(profile_yaml)) or {})
    return validate(prof, _docs(sources))


@server.tool(annotations=READ_ONLY)
@clear_errors
def criteria_coverage(profile_yaml: str, model_path: str, network: str | None = None) -> dict:
    """For each pipe in the model, which rule sets each limit, and which pipes have no applicable rule
    (those checks will be reported as not checked)."""
    prof = profile_from_dict(yaml.safe_load(text_or_file(profile_yaml)) or {})
    return coverage(prof, landxml.load(resolve(model_path)), network)


@server.tool(annotations=WRITES_NEW_FILE)
@clear_errors_async
async def save_criteria(profile_yaml: str, sources: list[str], out_path: str, ctx: Context,
                        approved_by: str | None = None) -> dict:
    """Save the profile as the project's approved criteria (a NEW .yaml file). It must pass validation
    first. The engineer is asked to approve the rule list in the client before anything is written."""
    out = resolve_new(out_path)
    docs = _docs(sources)
    prof = profile_from_dict(yaml.safe_load(text_or_file(profile_yaml)) or {})
    v = validate(prof, docs)
    if not v["ok"]:
        raise ToolError("Not saved: the profile has problems. Fix them and validate again:\n- " + "\n- ".join(v["problems"]))
    listing = "\n".join(f"  {r.id}: {r.limit} = {r.value:g} {r.unit} ({r.conditions()}) - {r.citation.short()}"
                        for r in prof.rules)
    name, method = await ask_engineer(ctx, f"Save these {len(prof.rules)} rules as the project criteria "
                                           f"'{prof.name}' in {out.name}?\n{listing}", approved_by)
    if name is None:
        return {"saved": False, "reason": f"The engineer did not approve ({method}). Nothing was written."}
    prof.documents = [{"name": d.name, "source": d.source, "sha256": d.sha256} for d in docs]
    approve(prof, name, method)
    out.write_text(prof.to_yaml())
    return {"saved": True, "path": str(out), "approved_by": name, "approval_method": method,
            "rules": len(prof.rules), "use_with": "run_qa(criteria_path=...) and propose_fixes(criteria_path=...)"}


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
