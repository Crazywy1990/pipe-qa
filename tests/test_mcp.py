"""End-to-end: start the MCP server over stdio and call it like an agent would."""
import importlib.util
import json
import os
import sys
from pathlib import Path

import anyio
import pytest

mcp = pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters, stdio_client  # noqa: E402
from mcp import types  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("make_sample", ROOT / "examples" / "make_sample.py")
ms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ms)


def _attr(obj, snake, camel):
    """SDK 2.x uses snake_case field names, 1.x uses camelCase."""
    return getattr(obj, snake) if hasattr(obj, snake) else getattr(obj, camel)


def _payload(result):
    sc = _attr(result, "structured_content", "structuredContent")
    if sc:
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


async def _session_run(env, fn, elicit=None):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("PIPEQA_")}
    params = StdioServerParameters(command=sys.executable, args=["-m", "pipeqa.mcp_server"],
                                   env={**clean, **env, "PYTHONPATH": str(ROOT)})
    kw = {"elicitation_callback": elicit} if elicit else {}
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w, **kw) as s:
            await s.initialize()
            return await fn(s)


def test_tools_are_read_only_and_qa_runs(tmp_path):
    model = tmp_path / "m.xml"
    model.write_text(ms.build())

    async def go(s):
        tools = (await s.list_tools()).tools
        names = {t.name for t in tools}
        assert names == {"open_model", "list_pipes", "list_structures", "run_qa", "explain_check",
                         "propose_fixes", "apply_fixes", "verify_changes"}
        writers = {t.name for t in tools if not _attr(t.annotations, 'read_only_hint', 'readOnlyHint')}
        assert writers == {"apply_fixes", "verify_changes"}
        assert not any(_attr(t.annotations, 'destructive_hint', 'destructiveHint') for t in tools)

        summary = _payload(await s.call_tool("open_model", {"path": str(model)}))
        assert summary["networks"][0]["pipes"] == 5

        pipes = _payload(await s.call_tool("list_pipes", {"path": str(model), "network": "Storm"}))
        p2 = next(p for p in pipes if p["name"] == "P-2")
        assert p2["slope_pct"] == pytest.approx(0.05, abs=1e-3)

        qa = _payload(await s.call_tool("run_qa", {"path": str(model)}))
        assert qa["summary"]["errors"] == 5 and qa["summary"]["warnings"] == 3
        found = {(f["check"], f["element"]) for f in qa["findings"]}
        assert ("COVER_MIN", "P-1") in found

        bad = await s.call_tool("list_pipes", {"path": str(model), "network": "Sanitary"})
        assert _attr(bad, "is_error", "isError") and "No pipe network named 'Sanitary'" in bad.content[0].text

        ex = _payload(await s.call_tool("explain_check", {"code": "cover_min"}))
        assert ex["limits"] == {"min_cover_ft": 1.5}
        return True

    assert anyio.run(_session_run, {"PIPEQA_ROOT": str(tmp_path)}, go)


def test_root_restriction_blocks_other_folders(tmp_path):
    allowed, other = tmp_path / "allowed", tmp_path / "other"
    allowed.mkdir()
    other.mkdir()
    outside = other / "m.xml"
    outside.write_text(ms.build())

    async def go(s):
        res = await s.call_tool("open_model", {"path": str(outside)})
        assert _attr(res, 'is_error', 'isError')
        assert "outside PIPEQA_ROOT" in res.content[0].text
        return True

    assert anyio.run(_session_run, {"PIPEQA_ROOT": str(allowed)}, go)


def _ids(proposals, check, element):
    return next(p["id"] for p in proposals if p["finding"]["check"] == check and p["finding"]["element"] == element)


def _accept(name, seen):
    async def cb(context, params):
        seen.append(params.message)
        return types.ElicitResult(action="accept", content={"approve": True, "engineer_name": name})
    return cb


def test_apply_asks_the_engineer_and_records_their_name(tmp_path):
    model = tmp_path / "m.xml"
    model.write_text(ms.build())
    seen = []

    async def go(s):
        plan = _payload(await s.call_tool("propose_fixes", {"path": str(model)}))
        rim = _ids(plan["proposals"], "RIM_SURFACE", "S-4")
        res = _payload(await s.call_tool("apply_fixes", {
            "path": str(model), "fix_ids": [rim], "out_path": str(tmp_path / "fixed.xml"),
            "approved_by": "the agent"}))
        assert res["applied"] is True
        assert res["approved_by"] == "Ying Wu"  # the engineer's answer wins over the agent's argument
        assert res["approval_method"].startswith("confirmed by the engineer")
        assert res["qa_after"]["warnings"] == 2
        return True

    assert anyio.run(_session_run, {"PIPEQA_ROOT": str(tmp_path)}, go, _accept("Ying Wu", seen))
    assert "rim of S-4: 16.70 -> 16.20 ft" in seen[0]
    assert (tmp_path / "fixed.xml").exists() and (tmp_path / "fixed.xml.changes.json").exists()


def test_declined_approval_writes_nothing(tmp_path):
    model = tmp_path / "m.xml"
    model.write_text(ms.build())

    async def decline(context, params):
        return types.ElicitResult(action="decline")

    async def go(s):
        res = _payload(await s.call_tool("apply_fixes", {
            "path": str(model), "fix_ids": ["FIX-1"], "out_path": str(tmp_path / "fixed.xml")}))
        assert res["applied"] is False
        return True

    assert anyio.run(_session_run, {}, go, decline)
    assert not (tmp_path / "fixed.xml").exists()


def test_client_that_cannot_ask_is_refused_by_default(tmp_path):
    model = tmp_path / "m.xml"
    model.write_text(ms.build())

    async def go(s):
        res = await s.call_tool("apply_fixes", {
            "path": str(model), "fix_ids": ["FIX-1"], "out_path": str(tmp_path / "fixed.xml"),
            "approved_by": "the agent"})
        assert _attr(res, "is_error", "isError")
        assert "cannot ask the engineer" in res.content[0].text
        return True

    assert anyio.run(_session_run, {}, go)
    assert not (tmp_path / "fixed.xml").exists()


def test_unconfirmed_mode_is_labelled_in_the_log(tmp_path):
    model = tmp_path / "m.xml"
    model.write_text(ms.build())

    async def go(s):
        res = _payload(await s.call_tool("apply_fixes", {
            "path": str(model), "fix_ids": ["FIX-1"], "out_path": str(tmp_path / "fixed.xml"),
            "approved_by": "Ying Wu"}))
        assert res["applied"] is True and res["approval_method"].startswith("UNCONFIRMED")
        return True

    assert anyio.run(_session_run, {"PIPEQA_ALLOW_UNCONFIRMED": "1"}, go)


def test_apply_cannot_write_outside_root(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    model = allowed / "m.xml"
    model.write_text(ms.build())

    async def go(s):
        res = await s.call_tool("apply_fixes", {
            "path": str(model), "fix_ids": ["FIX-1"], "out_path": str(tmp_path / "escape.xml")})
        assert _attr(res, "is_error", "isError") and "outside PIPEQA_ROOT" in res.content[0].text
        return True

    assert anyio.run(_session_run, {"PIPEQA_ROOT": str(allowed)}, go, _accept("Ying Wu", []))
    assert not (tmp_path / "escape.xml").exists()


def test_verify_changes_over_mcp(tmp_path):
    model = tmp_path / "m.xml"
    model.write_text(ms.build())
    fixed = tmp_path / "fixed.xml"

    async def go(s):
        plan = _payload(await s.call_tool("propose_fixes", {"path": str(model)}))
        rim = _ids(plan["proposals"], "RIM_SURFACE", "S-4")
        _payload(await s.call_tool("apply_fixes", {"path": str(model), "fix_ids": [rim], "out_path": str(fixed)}))
        # the designer "forgot" to make the change: re-export equals the original
        forgot = tmp_path / "export.xml"
        forgot.write_text(model.read_text())
        r = _payload(await s.call_tool("verify_changes", {
            "change_log_path": str(tmp_path / "fixed.xml.changes.json"), "export_path": str(forgot),
            "out_path": str(tmp_path / "verification.json")}))
        assert r["verdict"] == "does not match the approved changes"
        assert r["approved_changes"][0]["status"] == "not made"
        good = _payload(await s.call_tool("verify_changes", {
            "change_log_path": str(tmp_path / "fixed.xml.changes.json"), "export_path": str(fixed)}))
        assert good["verdict"] == "matches the approved changes" and good["ok"]
        return True

    assert anyio.run(_session_run, {"PIPEQA_ROOT": str(tmp_path)}, go, _accept("Ying Wu", []))
    assert (tmp_path / "verification.json").exists()
