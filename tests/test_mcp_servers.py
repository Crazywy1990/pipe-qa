"""End-to-end tests of the standards and quantities MCP servers, called the way an agent would."""
import functools
import http.server
import json
import os
import shutil
import sys
import threading
from pathlib import Path

import anyio
import pytest
import yaml

mcp = pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters, stdio_client, types  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"


def _attr(obj, snake, camel):
    return getattr(obj, snake) if hasattr(obj, snake) else getattr(obj, camel)


def _payload(result):
    if _attr(result, "is_error", "isError"):
        raise AssertionError(result.content[0].text)
    sc = _attr(result, "structured_content", "structuredContent")
    if sc:
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


async def _run(module, env, fn, elicit=None):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("PIPEQA_")}
    params = StdioServerParameters(command=sys.executable, args=["-m", module],
                                   env={**clean, **env, "PYTHONPATH": str(ROOT)})
    kw = {"elicitation_callback": elicit} if elicit else {}
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w, **kw) as s:
            await s.initialize()
            return await fn(s)


def _accept(name, seen):
    async def cb(context, params):
        seen.append(params.message)
        return types.ElicitResult(action="accept", content={"approve": True, "engineer_name": name})
    return cb


@pytest.fixture()
def work(tmp_path):
    for sub in ("criteria", "payitems"):
        shutil.copytree(EX / sub, tmp_path / sub)
    for f in ("sample_storm.xml", "sample_storm_v2.xml"):
        shutil.copy(EX / f, tmp_path / f)
    return tmp_path


@pytest.fixture(scope="module")
def web():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(EX))
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_standards_server_builds_validates_and_saves_criteria(work):
    docx = str(work / "criteria" / "SAMPLE_drainage_criteria.docx")
    draft = str(work / "criteria" / "SAMPLE_profile_drafted_from_docx.yaml")
    out = work / "project_criteria.yaml"
    seen = []

    async def go(s):
        tools = {t.name: t for t in (await s.list_tools()).tools}
        assert set(tools) == {"read_document", "criteria_from_table", "validate_criteria", "criteria_coverage",
                              "save_criteria"}
        writers = {n for n, t in tools.items() if not _attr(t.annotations, "read_only_hint", "readOnlyHint")}
        assert writers == {"save_criteria"}

        doc = _payload(await s.call_tool("read_document", {"source": docx}))
        assert any(c["locator"] == "table 1, row 3" for c in doc["chunks"])

        table = _payload(await s.call_tool("criteria_from_table",
                                           {"source": str(work / "criteria" / "SAMPLE_criteria_table.xlsx")}))
        assert table["rules"] == 8 and table["validation"]["ok"]

        v = _payload(await s.call_tool("validate_criteria", {"profile_yaml": draft, "sources": [docx]}))
        assert v["ok"]
        bad = yaml.safe_load(Path(draft).read_text())
        bad["rules"][1]["value"] = 2.0
        v2 = _payload(await s.call_tool("validate_criteria", {"profile_yaml": yaml.safe_dump(bad), "sources": [docx]}))
        assert not v2["ok"] and any("R2" in p for p in v2["problems"])

        cov = _payload(await s.call_tool("criteria_coverage",
                                         {"profile_yaml": draft, "model_path": str(work / "sample_storm.xml")}))
        assert any("max_slope_pct" in g for g in cov["gaps"])

        refused = await s.call_tool("save_criteria", {"profile_yaml": yaml.safe_dump(bad), "sources": [docx],
                                                      "out_path": str(work / "bad.yaml")})
        assert _attr(refused, "is_error", "isError") and "has problems" in refused.content[0].text

        saved = _payload(await s.call_tool("save_criteria", {"profile_yaml": draft, "sources": [docx],
                                                             "out_path": str(out), "approved_by": "the agent"}))
        assert saved["saved"] and saved["approved_by"] == "Ying Wu"
        return True

    assert anyio.run(_run, "pipeqa.standards_server", {"PIPEQA_ROOT": str(work)}, go, _accept("Ying Wu", seen))
    assert not (work / "bad.yaml").exists()
    assert "R2: min_cover_ft = 3 ft (HDPE)" in seen[0]
    data = yaml.safe_load(out.read_text())
    assert data["approved_by"] == "Ying Wu" and len(data["documents"][0]["sha256"]) == 64

    # the saved criteria now drive QA in the pipe-qa server
    async def qa(s):
        r = _payload(await s.call_tool("run_qa", {"path": str(work / "sample_storm.xml"), "criteria_path": str(out)}))
        f = {(x["check"], x["element"]): x for x in r["findings"]}
        assert f[("COVER_MIN", "P-5")]["criterion"].startswith("R2:")
        assert "approved by Ying Wu" in r["summary"]["criteria_source"]
        ex = _payload(await s.call_tool("explain_check", {"code": "COVER_MIN", "criteria_path": str(out)}))
        assert {r_["id"] for r_ in ex["rules"]} == {"R1", "R2"}
        return True

    assert anyio.run(_run, "pipeqa.mcp_server", {"PIPEQA_ROOT": str(work)}, qa)


def test_qto_server_quantities_bid_table_and_diff(work, web):
    v1, v2 = str(work / "sample_storm.xml"), str(work / "sample_storm_v2.xml")
    pay = str(work / "payitems" / "SAMPLE_pay_items.xlsx")
    pmap = str(work / "payitems" / "SAMPLE_pay_item_map.yaml")

    async def go(s):
        tools = {t.name: t for t in (await s.list_tools()).tools}
        assert set(tools) == {"quantities", "read_pay_items", "validate_pay_items", "bid_table", "compare_versions",
                              "suggest_pay_items", "remember_pay_item", "list_pay_library"}
        writers = {n for n, t in tools.items() if not _attr(t.annotations, "read_only_hint", "readOnlyHint")}
        assert writers == {"bid_table", "remember_pay_item"}

        q = _payload(await s.call_tool("quantities", {"path": v1}))
        assert {g["label"]: g["quantity"] for g in q}['24" round pipe, RCP'] == 650

        cands = _payload(await s.call_tool("read_pay_items", {"source": f"{web}/payitems/SAMPLE_pay_items.html"}))
        assert {c["item"] for c in cands["candidates"]} == {"990-018-001", "990-024-001", "990-030-001", "990-400-048"}

        v = _payload(await s.call_tool("validate_pay_items", {"map_yaml": pmap, "sources": [pay], "model_path": v1}))
        assert v["ok"]

        bt = _payload(await s.call_tool("bid_table", {"model_path": v1, "map_yaml": pmap, "sources": [pay],
                                                      "out_path": str(work / "bid.xlsx")}))
        assert {r["item"]: r["quantity"] for r in bt["rows"]}["990-024-001"] == 650
        assert Path(bt["written"]).exists()

        again = await s.call_tool("bid_table", {"model_path": v1, "map_yaml": pmap, "sources": [pay],
                                                "out_path": str(work / "bid.xlsx")})
        assert _attr(again, "is_error", "isError") and "already exists" in again.content[0].text

        d = _payload(await s.call_tool("compare_versions", {"path_a": v1, "path_b": v2, "map_yaml": pmap}))
        for row in d["quantities"]:
            assert abs(row["delta"] - row["explained"]) < 0.01
        assert "S-7: added" in d["summary_text"]
        return True

    assert anyio.run(_run, "pipeqa.qto_server", {"PIPEQA_ROOT": str(work)}, go)


def test_pay_item_library_over_mcp(work):
    v1 = str(work / "sample_storm.xml")
    lib = str(work / "pay_item_library.yaml")
    seen = []

    async def go(s):
        before = _payload(await s.call_tool("suggest_pay_items", {"model_path": v1, "catalog": "FDOT"}))
        assert before["suggestions"] == [] and len(before["still_unmapped"]) == 5

        saved = _payload(await s.call_tool("remember_pay_item", {
            "catalog": "FDOT", "item": "990-030-001", "description": 'SAMPLE PIPE, ROUND, 30"', "unit": "LF",
            "kind": "pipe", "diam_in": 30, "shape": "CircPipe", "note": "engineer supplied, not in source"}))
        assert saved["saved"] and saved["provided_by"] == "Ying Wu"
        assert saved["map_entry"]["citation"]["type"] == "engineer"

        after = _payload(await s.call_tool("suggest_pay_items", {"model_path": v1, "catalog": "FDOT"}))
        assert [x["item"] for x in after["suggestions"]] == ["990-030-001"]

        bad = await s.call_tool("remember_pay_item", {"catalog": "FDOT", "item": "X", "description": "x",
                                                      "unit": "EA", "kind": "pipe", "diam_in": 18})
        assert _attr(bad, "is_error", "isError") and "doesn't fit pipe length" in bad.content[0].text

        listed = _payload(await s.call_tool("list_pay_library", {"catalog": "FDOT"}))
        assert len(listed["entries"]) == 1
        return True

    assert anyio.run(_run, "pipeqa.qto_server", {"PIPEQA_ROOT": str(work)}, go, _accept("Ying Wu", seen))
    assert "Later bids will use it without asking" in seen[0]
    assert Path(lib).exists()
