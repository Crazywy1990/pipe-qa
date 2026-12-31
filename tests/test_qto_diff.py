import importlib.util
from pathlib import Path

import pytest
import yaml

from pipeqa import documents as D
from pipeqa import load
from pipeqa.criteria_profile import load_profile
from pipeqa.diff import compare, summary_text
from pipeqa.qto import bid_table, load_pay_map, pay_item_candidates, quantities, validate_pay_map, write_bid_xlsx

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"
PAY = EX / "payitems" / "SAMPLE_pay_items.xlsx"
MAP = EX / "payitems" / "SAMPLE_pay_item_map.yaml"
V1, V2 = EX / "sample_storm.xml", EX / "sample_storm_v2.xml"
spec = importlib.util.spec_from_file_location("make_sample", EX / "make_sample.py")
ms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ms)


def q(model):
    return {g.label: (g.quantity, g.unit, g.elements) for g in quantities(model)}


def test_quantities_by_size_material_and_structure_type():
    got = q(load(V1))
    assert got['24" round pipe, RCP'] == (650.0, "LF", ["P-2", "P-3"])
    assert got['18" round pipe, HDPE'] == (200.0, "LF", ["P-5"])
    assert got["circular structure 48 in"][0:2] == (6, "EA")


def test_pay_item_candidates_found_in_source():
    items = {c["item"]: c["unit"] for c in pay_item_candidates(D.read(PAY))}
    assert items == {"990-018-001": "LF", "990-024-001": "LF", "990-030-001": "LF", "990-400-048": "EA"}


def test_fdot_style_numbers_are_recognized():
    doc = D.Document("t", "t", "0", "text", [D.Chunk("row 1", '430-174-124 | PIPE CULV, OPT MATL, ROUND, 24"SD | LF')])
    assert pay_item_candidates(doc)[0]["item"] == "430-174-124"


def test_pay_map_validates_and_bid_table_ties_out(tmp_path):
    m = load(V1)
    _, items = load_pay_map(str(MAP))
    v = validate_pay_map(items, [D.read(PAY)], quantities(m))
    assert v["ok"] and v["unmapped"] == []
    rows = {r["item"]: r["quantity"] for r in bid_table(quantities(m), items)}
    assert rows == {"990-018-001": 400, "990-024-001": 650, "990-030-001": 200, "990-400-048": 6}
    out = tmp_path / "bid.xlsx"
    write_bid_xlsx(bid_table(quantities(m), items), quantities(m), v["unmapped"], {"model": str(V1)}, out)
    from openpyxl import load_workbook
    assert load_workbook(out).sheetnames == ["Bid Items", "Quantities", "Notes"]


@pytest.mark.parametrize("edit, expect", [
    (lambda d: d["items"][0].update(unit="EA"), "doesn't fit pipe length"),
    (lambda d: d["items"][0].update(item="990-018-009"), "not in the quote"),
    (lambda d: d["items"][1]["citation"].update(quote="990-024-001 | SAMPLE PIPE 24 | LF"), "quote not found"),
    (lambda d: d["items"].append({**d["items"][0], "item": "990-018-001"}), "matches several pay items"),
])
def test_pay_map_problems_are_caught(edit, expect):
    data = yaml.safe_load(MAP.read_text())
    edit(data)
    _, items = load_pay_map(yaml.safe_dump(data))
    v = validate_pay_map(items, [D.read(PAY)], quantities(load(V1)))
    assert not v["ok"] and any(expect in p for p in v["problems"]), v["problems"]


def test_unmapped_quantities_are_listed():
    data = yaml.safe_load(MAP.read_text())
    data["items"] = [i for i in data["items"] if i["item"] != "990-030-001"]
    _, items = load_pay_map(yaml.safe_dump(data))
    v = validate_pay_map(items, [D.read(PAY)], quantities(load(V1)))
    assert [g["label"] for g in v["unmapped"]] == ['30" round pipe, RCP']


def test_diff_explains_every_quantity_change():
    _, items = load_pay_map(str(MAP))
    d = compare(load(V1), load(V2), items=items, criteria=load_profile(EX / "criteria" / "SAMPLE_profile_drafted_from_docx.yaml"))
    for row in d["quantities"]:
        assert row["delta"] == pytest.approx(row["explained"], abs=0.01), row
    pay = {r["item"]: r for r in d["pay_items"]}
    assert pay["990-024-001"]["delta"] == -650 and pay["990-030-001"]["delta"] == 650
    assert pay["990-400-048"]["delta"] == 1
    assert pay["990-018-001"]["delta"] == 0 and len(pay["990-018-001"]["because"]) == 2  # HDPE -> RCP, same item
    reasons = {c["element"]: c["reason"] for c in pay["990-030-001"]["because"]}
    assert reasons["P-6"] == "pipe added"
    assert "re-routed S-3-S-4 -> S-3-S-7" in reasons["P-3"]
    assert d["qa"]["after"]["errors"] == 0 and "COVER_MIN P-5" in d["qa"]["resolved"]
    text = summary_text(d)
    assert "S-7: added" in text and "material HDPE -> RCP" in text


def test_renamed_pipe_is_not_reported_as_removed_and_added(tmp_path):
    pipes = dict(ms.PIPES)
    pipes["P-4A"] = pipes.pop("P-4")
    b = tmp_path / "renamed.xml"
    b.write_text(ms.build(pipes=pipes))
    a = tmp_path / "a.xml"
    a.write_text(ms.build())
    d = compare(load(a), load(b))
    assert [p["change"] for p in d["pipes"]] == ["changed"]
    assert d["pipes"][0]["fields"]["name"] == {"before": "P-4", "after": "P-4A"}
    assert d["quantities"] == []


def test_identical_versions_have_no_changes():
    d = compare(load(V1), load(V1))
    assert d["pipes"] == [] and d["structures"] == [] and d["quantities"] == []
