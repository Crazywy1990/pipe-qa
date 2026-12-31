import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from pipeqa import load
from pipeqa.cli import main as cli
from pipeqa.fixes import apply_fixes, propose_fixes
from pipeqa.verify import load_log, summary_text, verify

ROOT = Path(__file__).resolve().parents[1]
NS = "http://www.landxml.org/schema/LandXML-1.2"


@pytest.fixture()
def fixed(tmp_path):
    """Original export, the approved fixed file, and its change log."""
    src = tmp_path / "before.xml"
    src.write_text((ROOT / "examples" / "sample_storm.xml").read_text())
    m = load(src)
    ids = [p.id for p in propose_fixes(m)["proposals"] if p.changes]
    out = tmp_path / "fixed.xml"
    apply_fixes(m, ids, out, "Ying Wu")
    return src, out, load_log(tmp_path / "fixed.xml.changes.json")


def edit(src: Path, dst: Path, fn) -> Path:
    """Simulate the designer's CAD re-export by editing the fixed file."""
    ET.register_namespace("", NS)
    tree = ET.parse(src)
    fn(tree.getroot())
    tree.write(dst, encoding="UTF-8", xml_declaration=True)
    return dst


def struct(root, name):
    return next(e for e in root.iter(f"{{{NS}}}Struct") if e.get("name") == name)


def invert(root, s, pipe):
    return next(e for e in struct(root, s) if e.get("refPipe") == pipe)


def run(src, export, log, **kw):
    return verify(log, load(src), load(export), **kw)


def test_exact_reexport_matches(fixed, tmp_path):
    src, out, log = fixed
    r = run(src, out, log)
    assert r["verdict"] == "matches the approved changes" and r["ok"]
    assert all(a["status"] == "made" for a in r["approved_changes"])
    assert r["other_changes"] == [] and r["qa"]["unexpected_findings"] == []


def test_cad_rounding_within_tolerance_counts_as_made(fixed, tmp_path):
    src, out, log = fixed
    exp = edit(out, tmp_path / "e.xml", lambda r: invert(r, "S-1", "P-1").set("elev", "13.494"))
    assert run(src, exp, log)["verdict"] == "matches the approved changes"


def test_missed_change_is_not_made(fixed, tmp_path):
    src, out, log = fixed
    exp = edit(out, tmp_path / "e.xml", lambda r: struct(r, "S-4").set("elevRim", "16.700"))
    r = run(src, exp, log)
    row = next(a for a in r["approved_changes"] if a["change"] == "rim of S-4")
    assert row["status"] == "not made" and r["verdict"] == "does not match the approved changes" and not r["ok"]
    assert "RIM_SURFACE S-4" in r["qa"]["unexpected_findings"]


def test_typo_is_a_different_value(fixed, tmp_path):
    src, out, log = fixed
    exp = edit(out, tmp_path / "e.xml", lambda r: invert(r, "S-2", "P-1").set("elev", "12.94"))
    row = next(a for a in run(src, exp, log)["approved_changes"] if a["change"] == "invert of P-1 at S-2")
    assert row["status"] == "different value" and row["in_export"] == 12.94


def test_unrelated_edit_and_auto_sump_are_listed_for_review(fixed, tmp_path):
    src, out, log = fixed
    def cad(r):
        struct(r, "S-6").set("elevRim", str(float(struct(r, "S-6").get("elevRim")) + 0.30))  # accidental
        struct(r, "S-2").set("elevSump", "11.50")                                             # rule moved sump
    r = run(src, edit(out, tmp_path / "e.xml", cad), log)
    assert r["verdict"] == "all approved changes made; other changes to review"
    other = {(o["element"], o["what"].split()[0]): o for o in r["other_changes"]}
    assert ("S-6", "rim") in other and not other[("S-6", "rim")]["related_to_approved"]
    assert other[("S-2", "sump")]["related_to_approved"] and "structure rules" in other[("S-2", "sump")]["note"]


def test_structure_added_in_cad_shows_up_and_resolves_the_length_warning(fixed, tmp_path):
    src, out, log = fixed
    def add_s7(r):
        structs = next(r.iter(f"{{{NS}}}Structs"))
        s7 = ET.SubElement(structs, f"{{{NS}}}Struct", name="S-7", elevRim="17.100", elevSump="10.90")
        ET.SubElement(s7, f"{{{NS}}}Center").text = "200.000 725.000"
        ET.SubElement(s7, f"{{{NS}}}CircStruct", diameter="48")
        ET.SubElement(s7, f"{{{NS}}}Invert", elev="11.400", flowDir="in", refPipe="P-3")
        ET.SubElement(s7, f"{{{NS}}}Invert", elev="11.400", flowDir="out", refPipe="P-6")
        p3 = next(e for e in r.iter(f"{{{NS}}}Pipe") if e.get("name") == "P-3")
        p3.set("refEnd", "S-7")
        p3.set("length", "225.000")
        s4 = struct(r, "S-4")
        inv = next(e for e in s4 if e.get("refPipe") == "P-3")
        inv.set("refPipe", "P-6")
        p6 = ET.SubElement(next(r.iter(f"{{{NS}}}Pipes")), f"{{{NS}}}Pipe", name="P-6", refStart="S-7",
                           refEnd="S-4", length="225.000")
        ET.SubElement(p6, f"{{{NS}}}CircPipe", diameter="30", thickness="3.5", material="RCP")
    r = run(src, edit(out, tmp_path / "e.xml", add_s7), log)
    whats = {(o["element"], o["what"]) for o in r["other_changes"]}
    assert ("S-7", "structure added (circular structure 48 in)") in whats
    assert ("P-6", "pipe added (S-7 -> S-4)") in whats
    assert ("P-3", "re-routed S-3-S-4 -> S-3-S-7") in whats
    assert r["qa"]["expected_but_gone"] == ["LENGTH_MAX P-3"] and r["qa"]["errors"] == 0
    # the approved P-3 invert at S-3 is still checked and made
    assert next(a for a in r["approved_changes"] if a["change"] == "invert of P-3 at S-3")["status"] == "made"


def test_wrong_baseline_cannot_verify(fixed, tmp_path):
    src, out, log = fixed
    other = tmp_path / "other_before.xml"
    other.write_text(src.read_text().replace('elevRim="19.6000"', 'elevRim="19.7000"', 1))
    r = verify(log, load(other), load(out))
    assert r["verdict"] == "cannot verify" and not r["ok"]


def test_deleted_element_is_missing(fixed, tmp_path):
    src, out, log = fixed
    def rename(r):
        s4 = struct(r, "S-4")
        s4.set("name", "S-4X")
        for p in r.iter(f"{{{NS}}}Pipe"):
            if p.get("refEnd") == "S-4":
                p.set("refEnd", "S-4X")
    row = next(a for a in run(src, edit(out, tmp_path / "e.xml", rename), log)["approved_changes"]
               if a["change"] == "rim of S-4")
    assert row["status"] == "missing" and "not in the export" in row["note"]


def test_cli_verify_writes_record_and_sets_exit_code(fixed, tmp_path, capsys):
    src, out, log = fixed
    ok = cli(["verify", str(tmp_path / "fixed.xml.changes.json"), str(out), "--out", str(tmp_path / "v.json")])
    bad_export = edit(out, tmp_path / "bad.xml", lambda r: struct(r, "S-4").set("elevRim", "16.700"))
    bad = cli(["verify", str(tmp_path / "fixed.xml.changes.json"), str(bad_export)])
    text = capsys.readouterr().out
    assert ok == 0 and bad == 1 and "VERDICT: matches" in text and "[not made]" in text
    assert json.loads((tmp_path / "v.json").read_text())["verdict"] == "matches the approved changes"
