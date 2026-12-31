from pathlib import Path

import pytest
import yaml

from pipeqa import documents as D
from pipeqa import load, paylib
from pipeqa.cli import main as cli
from pipeqa.qto import bid_table, load_pay_map, quantities, validate_pay_map

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"
MODEL = EX / "sample_storm.xml"
PAY = EX / "payitems" / "SAMPLE_pay_items.xlsx"
MAP = EX / "payitems" / "SAMPLE_pay_item_map.yaml"
PIPE30 = {"kind": "pipe", "shape": "CircPipe", "diam_in": 30, "materials": ["any"]}


def partial_source():
    """The pay-item list without the 30-in item, so that quantity has no item in the source."""
    full = D.read(PAY)
    chunks = [c for c in full.chunks if "990-030-001" not in c.text]
    return D.Document("partial_pay_items.xlsx", "partial", "0", "xlsx", chunks)


def map_without_30():
    data = yaml.safe_load(MAP.read_text())
    data["items"] = [i for i in data["items"] if i["item"] != "990-030-001"]
    for i in data["items"]:
        i["citation"]["document"] = "partial_pay_items.xlsx"
    return load_pay_map(yaml.safe_dump(data))[1]


def test_engineer_supplied_item_is_reused_next_time(tmp_path):
    groups = quantities(load(MODEL))
    mapped = map_without_30()
    lib = paylib.load(tmp_path / "lib.yaml")
    first = paylib.suggest(groups, lib, "FDOT", [partial_source()], mapped)
    assert [g["label"] for g in first["still_unmapped"]] == ['30" round pipe, RCP']

    paylib.remember(lib, "FDOT", "990-030-001", 'SAMPLE PIPE, ROUND, 30"', "LF", PIPE30, "Ying Wu",
                    "named on the command line", note="per district estimator")

    again = paylib.suggest(groups, paylib.load(tmp_path / "lib.yaml"), "FDOT", [partial_source()], mapped)
    assert again["still_unmapped"] == []
    (s,) = again["suggestions"]
    assert s["item"] == "990-030-001" and s["citation"]["type"] == "engineer"
    assert s["basis"].startswith("engineer-provided (Ying Wu")


def test_engineer_items_validate_and_are_labelled_in_the_bid(tmp_path):
    groups = quantities(load(MODEL))
    lib = paylib.load(tmp_path / "lib.yaml")
    e = paylib.remember(lib, "FDOT", "990-030-001", 'SAMPLE PIPE, ROUND, 30"', "LF", PIPE30, "Ying Wu", "cli")
    items = map_without_30() + [e.as_pay_item()]
    v = validate_pay_map(items, [partial_source()], groups)
    assert v["ok"] and v["unmapped"] == [] and v["engineer_provided"] == ["990-030-001"]
    row = next(r for r in bid_table(groups, items) if r["item"] == "990-030-001")
    assert row["quantity"] == 200 and row["source"].startswith("ENGINEER-PROVIDED by Ying Wu")


def test_found_in_a_later_source_is_cited_to_the_source(tmp_path):
    lib = paylib.load(tmp_path / "lib.yaml")
    paylib.remember(lib, "FDOT", "990-030-001", 'SAMPLE PIPE, ROUND, 30"', "LF", PIPE30, "Ying Wu", "cli")
    res = paylib.suggest(quantities(load(MODEL)), lib, "FDOT", [D.read(PAY)], map_without_30())
    (s,) = res["suggestions"]
    assert s["citation"]["document"] == "SAMPLE_pay_items.xlsx" and s["basis"] == "found in this pay-item source"


def test_items_stay_in_their_catalog(tmp_path):
    lib = paylib.load(tmp_path / "lib.yaml")
    paylib.remember(lib, "FDOT", "990-030-001", "x", "LF", PIPE30, "Ying Wu", "cli")
    res = paylib.suggest(quantities(load(MODEL)), lib, "TxDOT", [], map_without_30())
    assert res["suggestions"] == [] and res["still_unmapped"]


def test_material_specific_item_beats_any_material(tmp_path):
    lib = paylib.load(tmp_path / "lib.yaml")
    paylib.remember(lib, "FDOT", "A-18", "any 18", "LF", {"kind": "pipe", "diam_in": 18, "materials": ["any"]},
                    "Ying Wu", "cli")
    paylib.remember(lib, "FDOT", "B-18", "HDPE 18", "LF", {"kind": "pipe", "diam_in": 18, "materials": ["HDPE"]},
                    "Ying Wu", "cli")
    groups = {g.label: g for g in quantities(load(MODEL))}
    assert lib.lookup(groups['18" round pipe, HDPE'], "FDOT").item == "B-18"
    assert lib.lookup(groups['18" round pipe, RCP'], "FDOT").item == "A-18"


def test_new_answer_supersedes_old_but_keeps_history(tmp_path):
    path = tmp_path / "lib.yaml"
    lib = paylib.load(path)
    old = paylib.remember(lib, "FDOT", "OLD-30", "old", "LF", PIPE30, "Ying Wu", "cli")
    same = paylib.remember(lib, "FDOT", "OLD-30", "old", "LF", PIPE30, "Ying Wu", "cli")
    assert same.id == old.id and len(lib.entries) == 1
    new = paylib.remember(lib, "FDOT", "NEW-30", "new", "LF", PIPE30, "Ying Wu", "cli", note="item renumbered")
    reloaded = paylib.load(path)
    assert [e.item for e in reloaded.entries] == ["OLD-30", "NEW-30"]
    assert reloaded.entries[0].superseded_by == new.id
    g30 = next(g for g in quantities(load(MODEL)) if g.diam_in == 30)
    assert reloaded.lookup(g30, "FDOT").item == "NEW-30"


@pytest.mark.parametrize("unit, match, expect", [
    ("EA", PIPE30, "doesn't fit pipe length"),
    ("LF", {"kind": "pipe"}, "needs match.diam_in"),
    ("LF", {"kind": "structure", "struct_type": "x"}, "doesn't fit a structure count"),
    ("LF", {"kind": "culvert"}, "must be 'pipe' or 'structure'"),
])
def test_bad_entries_are_refused(tmp_path, unit, match, expect):
    lib = paylib.load(tmp_path / "lib.yaml")
    with pytest.raises(ValueError, match=expect):
        paylib.remember(lib, "FDOT", "X", "x", unit, match, "Ying Wu", "cli")
    assert not (tmp_path / "lib.yaml").exists()


def test_cli_remember_list_and_suggest(tmp_path, capsys):
    lib = str(tmp_path / "lib.yaml")
    assert cli(["payitem", "remember", "--catalog", "FDOT", "--item", "990-030-001", "--unit", "LF", "--kind", "pipe",
                "--diam", "30", "--by", "Ying Wu", "--library", lib]) == 0
    assert cli(["payitem", "list", "--library", lib]) == 0
    assert cli(["payitem", "suggest", str(MODEL), "--catalog", "FDOT", "--library", lib]) == 0
    out = capsys.readouterr().out
    assert "Saved L1" in out and "990-030-001 LF" in out and "STILL NO PAY ITEM" in out  # 18/24/structures unmapped
