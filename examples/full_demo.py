"""The whole workflow over MCP, across the three servers, the way an agent would call them.

    python examples/full_demo.py

  1. Standards: read the engineer's criteria document, validate the drafted
     rules against it, check coverage, save as approved project criteria.
  2. QA: run the checks under those criteria, propose fixes, apply the chosen
     ones to a new file after the engineer approves.
  3. Quantities: read the pay-item source, validate the map, make the bid
     table, and explain what changed between two submittals.

The agent's drafting step (writing rules from the Word document and the
pay-item map from the pay-item list) is represented by the files in
examples/criteria and examples/payitems; an LLM agent writes those itself.
The engineer's approvals are scripted. All values and items are SAMPLE data.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters, stdio_client, types

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def payload(result):
    if getattr(result, "is_error", None) or getattr(result, "isError", None):
        raise SystemExit(f"tool error: {result.content[0].text}")
    sc = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if sc:
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


def say(title: str) -> None:
    print(f"\n=== {title} " + "=" * max(0, 72 - len(title)))


async def engineer(context, params):
    print("\n  [approval prompt shown to the engineer]")
    for line in params.message.splitlines():
        print(f"  | {line}")
    print("  engineer: approve, name = Ying Wu (demo)")
    return types.ElicitResult(action="accept", content={"approve": True, "engineer_name": "Ying Wu (demo)"})


async def session(module: str, work: Path, fn):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PIPEQA_ROOT": str(work)}
    params = StdioServerParameters(command=sys.executable, args=["-m", module], env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w, elicitation_callback=engineer) as s:
            await s.initialize()
            return await fn(s)


def reexport(fixed: Path, out: Path) -> str:
    """Stand-in for the designer's CAD round trip: start from the approved file, then make the kind of
    differences a real re-export has: one approved change missed, a sump the CAD structure rules moved, and an
    unapproved rim edit (S-6 had an approved invert change, but nobody approved changing its rim)."""
    import xml.etree.ElementTree as ET
    ns = "http://www.landxml.org/schema/LandXML-1.2"
    ET.register_namespace("", ns)
    tree = ET.parse(fixed)
    st = {e.get("name"): e for e in tree.getroot().iter(f"{{{ns}}}Struct")}
    log = json.loads(Path(str(fixed) + ".changes.json").read_text())
    rim = next(c for c in log["changes"] if c["field"] == "rim")
    st[rim["element"]].set("elevRim", f"{rim['old']:.4f}")                      # missed
    st["S-2"].set("elevSump", f"{float(st['S-2'].get('elevSump')) - 0.50:.4f}")  # CAD rule
    st["S-6"].set("elevRim", f"{float(st['S-6'].get('elevRim')) + 0.30:.4f}")    # unapproved
    tree.write(out, encoding="UTF-8", xml_declaration=True)
    return str(out)


async def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="pipeqa-full-"))
    for sub in ("criteria", "payitems"):
        shutil.copytree(HERE / sub, work / sub)
    for f in ("sample_storm.xml", "sample_storm_v2.xml"):
        shutil.copy(HERE / f, work / f)
    v1, v2 = str(work / "sample_storm.xml"), str(work / "sample_storm_v2.xml")
    docx = str(work / "criteria" / "SAMPLE_drainage_criteria.docx")
    draft = str(work / "criteria" / "SAMPLE_profile_drafted_from_docx.yaml")
    criteria = str(work / "project_criteria.yaml")
    pay, pmap = str(work / "payitems" / "SAMPLE_pay_items.xlsx"), str(work / "payitems" / "SAMPLE_pay_item_map.yaml")

    async def standards(s):
        say("STANDARDS 1. read_document (the engineer's criteria document)")
        doc = payload(await s.call_tool("read_document", {"source": docx}))
        for c in doc["chunks"][2:9]:
            print(f"  {c['locator']:48} | {c['text'][:62]}")
        print("  ... the agent drafts rules from this text, citing locators and exact quotes")
        say("STANDARDS 2. validate_criteria (every rule checked against the document)")
        v = payload(await s.call_tool("validate_criteria", {"profile_yaml": draft, "sources": [docx]}))
        for r in v["rules"]:
            print(f"  {r['status']:9} {r['id']}: {r['limit']} = {r['value']:g} {r['unit']} ({r['applies_to']})")
        say("STANDARDS 3. criteria_coverage (which pipes have no rule)")
        cov = payload(await s.call_tool("criteria_coverage", {"profile_yaml": draft, "model_path": v1}))
        print("  " + "\n  ".join(cov["gaps"][:3]) + ("\n  ..." if len(cov["gaps"]) > 3 else ""))
        say("STANDARDS 4. save_criteria")
        saved = payload(await s.call_tool("save_criteria", {"profile_yaml": draft, "sources": [docx],
                                                            "out_path": criteria}))
        print(f"\n  saved {saved['path']} approved by {saved['approved_by']}")

    async def qa(s):
        say("QA 1. run_qa under the project criteria")
        r = payload(await s.call_tool("run_qa", {"path": v1, "criteria_path": criteria}))
        print(f"  {r['summary']['errors']} errors, {r['summary']['warnings']} warnings; "
              f"not checked (no rule): {r['summary']['not_checked']}")
        for f in r["findings"]:
            print(f"  [{f['severity']}] {f['check']} {f['element']}  <- {f['criterion'][:58]}")
        say("QA 2. propose_fixes")
        plan = payload(await s.call_tool("propose_fixes", {"path": v1, "criteria_path": criteria}))
        for p in plan["proposals"]:
            print(f"  {p['id']} [{p['judgment']}] {p['summary'][:80]}")
        auto = [p["id"] for p in plan["proposals"] if p["changes"]]
        say("QA 3. apply_fixes (engineer picks all automatic fixes; applied in order, each recomputed)")
        res = payload(await s.call_tool("apply_fixes", {"path": v1, "fix_ids": auto, "criteria_path": criteria,
                                                        "out_path": str(work / "sample_storm_fixed.xml")}))
        print(f"\n  errors {res['qa_before']['errors']} -> {res['qa_after']['errors']}, warnings "
              f"{res['qa_before']['warnings']} -> {res['qa_after']['warnings']}; remaining: "
              f"{[f['check'] + ' ' + f['element'] for f in res['remaining_findings']]}")

        say("QA 4. verify_changes (the designer made the changes in CAD and re-exported)")
        export = reexport(work / "sample_storm_fixed.xml", work / "sample_storm_cad_export.xml")
        print("  simulated re-export: designer missed one change; CAD moved a sump; an unapproved rim edit at S-6")
        vr = payload(await s.call_tool("verify_changes", {
            "change_log_path": str(work / "sample_storm_fixed.xml.changes.json"), "export_path": export,
            "criteria_path": criteria, "out_path": str(work / "verification.json")}))
        print("  " + vr["summary_text"].replace("\n", "\n  "))

    async def qto(s):
        say("QUANTITIES 1. read_pay_items (the engineer's pay-item source)")
        c = payload(await s.call_tool("read_pay_items", {"source": pay}))
        for x in c["candidates"]:
            print(f"  {x['item']}  {x['unit']}  {x['locator']}")
        say("QUANTITIES 2. validate_pay_items + bid_table for submittal 1")
        v = payload(await s.call_tool("validate_pay_items", {"map_yaml": pmap, "sources": [pay], "model_path": v1}))
        print(f"  map valid: {v['ok']}; unmapped quantities: {len(v['unmapped'])}")
        bt = payload(await s.call_tool("bid_table", {"model_path": v1, "map_yaml": pmap, "sources": [pay],
                                                     "out_path": str(work / "bid_submittal1.xlsx")}))
        for row in bt["rows"]:
            print(f"  {row['item']}  {row['description'][:44]:44} {row['quantity']:>6} {row['unit']}")
        print(f"  written: {bt['written']}")
        say("QUANTITIES 3. compare_versions: why did quantities change since submittal 1?")
        d = payload(await s.call_tool("compare_versions", {"path_a": v1, "path_b": v2, "map_yaml": pmap,
                                                           "criteria_path": criteria}))
        print("  " + d["summary_text"].replace("\n", "\n  "))

    await session("pipeqa.standards_server", work, standards)
    await session("pipeqa.mcp_server", work, qa)
    await session("pipeqa.qto_server", work, qto)
    print(f"\nAll files are in {work}")


if __name__ == "__main__":
    anyio.run(main)
