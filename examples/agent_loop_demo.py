"""Walk through the agent loop over MCP, the way an AI agent would call the tools.

    python examples/agent_loop_demo.py            # uses examples/sample_storm.xml

It starts the pipe-qa MCP server, then: open the model -> run QA -> propose
fixes -> the engineer picks fixes and approves them in the approval prompt ->
apply to a new file -> run QA again -> show what still needs CAD work.

The "engineer" here is scripted so the demo runs on its own. In real use an
agent (for example Claude) makes these calls and the engineer answers the
approval prompt in their MCP client.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters, stdio_client, types

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def payload(result):
    sc = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if sc:
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    text = result.content[0].text
    if getattr(result, "is_error", None) or getattr(result, "isError", None):
        raise SystemExit(f"tool error: {text}")
    return json.loads(text)


def say(title: str) -> None:
    print(f"\n=== {title} " + "=" * max(0, 70 - len(title)))


async def engineer_approves(context, params):
    say("Approval prompt shown to the engineer")
    print(params.message)
    print("\nEngineer: approve = yes, name = Ying Wu (demo)")
    return types.ElicitResult(action="accept", content={"approve": True, "engineer_name": "Ying Wu (demo)"})


def pick(proposals: list[dict]) -> list[str]:
    """The engineer's choices for the sample network (scripted for the demo)."""
    want = {("RIM_SURFACE", "S-4"),      # mechanical
            ("COVER_MIN", "P-1"),        # lower the pipe rather than raise the grade
            ("SIZE_DECREASE", "S-2"),    # upsize, pending a capacity check
            ("SLOPE_ADVERSE", "P-5"),    # the downstream invert was mistyped
            ("SLOPE_MIN", "P-2")}        # steepen to meet velocity
    return [p["id"] for p in proposals if (p["finding"]["check"], p["finding"]["element"]) in want]


async def main(model: Path) -> None:
    work = Path(tempfile.mkdtemp(prefix="pipeqa-demo-"))
    src = work / model.name
    src.write_bytes(model.read_bytes())
    out = work / (model.stem + "_fixed.xml")

    env = {**os.environ, "PYTHONPATH": str(ROOT), "PIPEQA_ROOT": str(work)}
    params = StdioServerParameters(command=sys.executable, args=["-m", "pipeqa.mcp_server"], env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w, elicitation_callback=engineer_approves) as s:
            await s.initialize()

            say("1. open_model")
            print(json.dumps(payload(await s.call_tool("open_model", {"path": str(src)}))["networks"]))

            say("2. run_qa")
            qa = payload(await s.call_tool("run_qa", {"path": str(src)}))
            print(f"{qa['summary']['errors']} errors, {qa['summary']['warnings']} warnings")
            for f in qa["findings"]:
                print(f"  [{f['severity']}] {f['check']} {f['element']}: {f['message']}")

            say("3. propose_fixes")
            plan = payload(await s.call_tool("propose_fixes", {"path": str(src)}))
            for p in plan["proposals"]:
                print(f"  {p['id']} [{p['judgment']}] {p['summary']}")
                if p["changes"]:
                    print(f"      what-if: errors -> {p['errors_after']}, warnings -> {p['warnings_after']}; "
                          f"introduces: {', '.join(p['introduces']) or 'none'}")
                else:
                    print(f"      {p['notes'][0]}")

            chosen = pick(plan["proposals"])
            say("4. The engineer picks fixes")
            print("  " + ", ".join(chosen) + "   (LENGTH_MAX needs a new structure, so it stays for CAD)")

            say("5. apply_fixes")
            res = payload(await s.call_tool("apply_fixes", {
                "path": str(src), "fix_ids": chosen, "out_path": str(out),
                "note": "Demo run on the synthetic sample"}))
            print(f"\napplied: {res['applied']} | approved by {res['approved_by']} ({res['approval_method']})")
            print(f"QA errors {res['qa_before']['errors']} -> {res['qa_after']['errors']}, "
                  f"warnings {res['qa_before']['warnings']} -> {res['qa_after']['warnings']}")
            print(f"new file: {res['output_file']}\nchange log: {res['change_log']}")

            say("6. run_qa on the new file")
            qa2 = payload(await s.call_tool("run_qa", {"path": str(out)}))
            for f in qa2["findings"]:
                print(f"  [{f['severity']}] {f['check']} {f['element']}: {f['message']}")

            say("7. propose_fixes again")
            plan2 = payload(await s.call_tool("propose_fixes", {"path": str(out)}))
            auto = [p for p in plan2["proposals"] if p["changes"]]
            print(f"  {len(auto)} automatic fixes left. For the engineer in CAD:")
            for p in plan2["proposals"]:
                if not p["changes"]:
                    print(f"  - {p['summary']}: {p['notes'][0]}")


if __name__ == "__main__":
    anyio.run(main, Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "sample_storm.xml")
