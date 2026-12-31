import importlib.util
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from pipeqa import Criteria, load, run_checks
from pipeqa.fixes import MECHANICAL, apply_fixes, propose_fixes

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("make_sample", ROOT / "examples" / "make_sample.py")
ms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ms)


@pytest.fixture()
def sample(tmp_path):
    p = tmp_path / "m.xml"
    p.write_text(ms.build())
    return load(p)


def by_check(plan):
    return {(p.finding["check"], p.finding["element"]): p for p in plan["proposals"]}


def attrs(path):
    """Every element's attributes, keyed by its path of names, for a semantic diff."""
    out = {}
    def walk(el, key):
        tag = el.tag.rsplit("}", 1)[-1]
        k = key + (tag, el.get("name") or el.get("refPipe") or el.get("id") or "")
        out[k] = dict(el.attrib)
        for c in el:
            walk(c, k)
    walk(ET.parse(path).getroot(), ())
    return out


def test_one_proposal_per_problem_and_duplicates_merged(sample):
    props = by_check(propose_fixes(sample))
    assert set(props) == {("COVER_MIN", "P-1"), ("INVERT_DROP", "S-3"), ("SIZE_DECREASE", "S-2"),
                          ("SLOPE_ADVERSE", "P-5"), ("SLOPE_MIN", "P-2"), ("LENGTH_MAX", "P-3"),
                          ("RIM_SURFACE", "S-4")}
    assert props[("SLOPE_MIN", "P-2")].also_for == ["VELOCITY_MIN P-2"]
    assert props[("RIM_SURFACE", "S-4")].judgment == MECHANICAL
    assert props[("COVER_MIN", "P-1")].judgment != MECHANICAL
    assert props[("LENGTH_MAX", "P-3")].changes == []


def test_proposals_stay_scoped(sample):
    p = by_check(propose_fixes(sample))[("SLOPE_ADVERSE", "P-5")]
    assert {(c.element, c.pipe) for c in p.changes} == {("S-5", "P-5")}


def test_slope_fix_meets_velocity_too(sample):
    p = by_check(propose_fixes(sample))[("SLOPE_MIN", "P-2")]
    assert "VELOCITY_MIN P-2" in p.resolves and "SLOPE_MIN P-2" in p.resolves


def test_upsizing_carries_downstream(sample):
    p = by_check(propose_fixes(sample))[("SIZE_DECREASE", "S-2")]
    assert {(c.element, c.new) for c in p.changes} == {("P-2", 30.0), ("P-3", 30.0)}
    assert p.introduces == []


def test_what_if_matches_the_written_file(sample, tmp_path):
    """The simulated result of each proposal equals QA on the file actually written."""
    for i, p in enumerate(q for q in propose_fixes(sample)["proposals"] if q.changes):
        out = tmp_path / f"fix{i}.xml"
        log = apply_fixes(sample, [p.id], out, "Test Engineer")
        assert (log["qa_after"]["errors"], log["qa_after"]["warnings"]) == (p.errors_after, p.warnings_after), p.id


def test_only_approved_values_change(sample, tmp_path):
    p = by_check(propose_fixes(sample))[("RIM_SURFACE", "S-4")]
    out = tmp_path / "rim.xml"
    apply_fixes(sample, [p.id], out, "Test Engineer")
    a, b = attrs(sample.path), attrs(out)
    assert a.keys() == b.keys()
    diffs = {k: (a[k], b[k]) for k in a if a[k] != b[k]}
    assert len(diffs) == 1
    (old, new), = diffs.values()
    assert float(old["elevRim"]) == pytest.approx(16.70, abs=1e-3)
    assert float(new["elevRim"]) == pytest.approx(16.20, abs=1e-3)


def test_loop_converges_to_what_needs_cad(sample, tmp_path):
    plan = propose_fixes(sample)
    ids = [p.id for p in plan["proposals"] if p.changes]
    out = tmp_path / "round1.xml"
    log = apply_fixes(sample, ids, out, "Test Engineer", note="all automatable proposals")
    assert log["qa_before"] == {"errors": 5, "warnings": 3}
    assert log["qa_after"]["errors"] == 0
    assert {(f["check"], f["element"]) for f in log["remaining_findings"]} == {("LENGTH_MAX", "P-3")}
    second = propose_fixes(load(out))
    assert all(not p.changes for p in second["proposals"])


def test_change_log(sample, tmp_path):
    out = tmp_path / "o.xml"
    pid = by_check(propose_fixes(sample))[("RIM_SURFACE", "S-4")].id
    apply_fixes(sample, [pid], out, "Ying Wu", note="demo")
    log = json.loads((tmp_path / "o.xml.changes.json").read_text())
    assert log["approved_by"] == "Ying Wu" and log["note"] == "demo"
    assert len(log["source_sha256"]) == 64 and log["source_sha256"] != log["output_sha256"]
    assert log["changes"][0]["description"].startswith("rim of S-4")


@pytest.mark.parametrize("kw, msg", [
    ({"approved_by": ""}, "approved_by is required"),
    ({"fix_ids": ["FIX-99"]}, "Unknown proposal IDs"),
    ({"fix_ids": []}, "List the proposal IDs"),
])
def test_apply_refuses_bad_requests(sample, tmp_path, kw, msg):
    args = {"fix_ids": ["FIX-1"], "out_path": tmp_path / "o.xml", "approved_by": "Ying Wu", **kw}
    with pytest.raises(ValueError, match=msg):
        apply_fixes(sample, **args)
    assert not (tmp_path / "o.xml").exists()


def test_apply_never_overwrites(sample, tmp_path):
    with pytest.raises(ValueError, match="overwrite the source"):
        apply_fixes(sample, ["FIX-1"], sample.path, "Ying Wu")
    existing = tmp_path / "exists.xml"
    existing.write_text("x")
    with pytest.raises(ValueError, match="already exists"):
        apply_fixes(sample, ["FIX-1"], existing, "Ying Wu")


def test_cad_only_proposal_cannot_be_applied(sample, tmp_path):
    pid = by_check(propose_fixes(sample))[("LENGTH_MAX", "P-3")].id
    with pytest.raises(ValueError, match="no automatic change"):
        apply_fixes(sample, [pid], tmp_path / "o.xml", "Ying Wu")


def test_metric_round_trip_writes_file_units(tmp_path):
    src = tmp_path / "metric.xml"
    src.write_text(ms.build(metric=True))
    m = load(src)
    ids = [p.id for p in propose_fixes(m)["proposals"] if p.changes]
    out = tmp_path / "metric_fixed.xml"
    log = apply_fixes(m, ids, out, "Test Engineer")
    assert log["qa_after"]["errors"] == 0
    rim = next(float(e.get("elevRim")) for e in ET.parse(out).getroot().iter()
               if e.tag.endswith("Struct") and e.get("name") == "S-4")
    assert rim == pytest.approx(16.20 * 0.3048, abs=2e-3)  # written back in meters


def test_overlapping_fixes_are_applied_in_order_not_merged(tmp_path):
    """Cover fix and adverse-slope fix both move P-5. Applied in order, P-5 ends up sloped correctly."""
    from pipeqa.criteria_profile import load_profile
    prof = load_profile(ROOT / "examples" / "criteria" / "SAMPLE_profile_drafted_from_docx.yaml")
    m = load(ROOT / "examples" / "sample_storm.xml")
    ids = [p.id for p in propose_fixes(m, prof)["proposals"] if p.changes]
    log = apply_fixes(m, ids, tmp_path / "o.xml", "Test Engineer", prof)
    assert {(f["check"], f["element"]) for f in log["remaining_findings"]} == {("LENGTH_MAX", "P-3")}
    assert len(log["steps"]) == len(ids)


def test_fix_already_resolved_by_an_earlier_one_is_skipped(sample, tmp_path):
    props = by_check(propose_fixes(sample))
    cover, drop = props[("COVER_MIN", "P-1")], props[("INVERT_DROP", "S-3")]
    assert "INVERT_DROP S-3" in cover.resolves
    log = apply_fixes(sample, [drop.id, cover.id], tmp_path / "o.xml", "Test Engineer")
    assert any(s.startswith(f"{drop.id}: already resolved") for s in log["steps"])
