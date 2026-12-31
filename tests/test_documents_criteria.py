import copy
import functools
import http.server
import threading
from pathlib import Path

import pytest
import yaml

from pipeqa import documents as D
from pipeqa import load, run_checks
from pipeqa.criteria_profile import (CriteriaError, coverage, load_profile, profile_from_dict,
                                     profile_from_template, validate)

ROOT = Path(__file__).resolve().parents[1]
CRIT = ROOT / "examples" / "criteria"
DOCX = CRIT / "SAMPLE_drainage_criteria.docx"
PDF = CRIT / "SAMPLE_drainage_criteria.pdf"
XLSX = CRIT / "SAMPLE_criteria_table.xlsx"
DRAFT = CRIT / "SAMPLE_profile_drafted_from_docx.yaml"
MODEL = ROOT / "examples" / "sample_storm.xml"


@pytest.fixture(scope="module")
def served():
    """A local web server for the pay-item and criteria web pages."""
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / "examples"))
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def draft():
    return yaml.safe_load(DRAFT.read_text())


# ------------------------------------------------------------- documents

def test_docx_has_sections_and_tables():
    d = D.read(DOCX)
    locs = {c.locator: c.text for c in d.chunks}
    assert "section '3.2 Pipe Cover', paragraph 2" in locs
    assert locs["table 1, row 3"] == "24 in to 36 in | 400"


def test_pdf_has_pages_and_headings():
    d = D.read(PDF)
    hits = D.find(d, "High density polyethylene (HDPE) pipe shall have a minimum cover of 3.0 ft.", "page 1")
    assert hits and hits[0].locator.startswith("page 1, 3.2 Pipe Cover")


def test_xlsx_rows():
    d = D.read(XLSX)
    assert any(c.locator == "sheet 'Criteria', row 5" and c.text.startswith("C2 | Minimum cover | 3") for c in d.chunks)


def test_csv_and_text(tmp_path):
    (tmp_path / "c.csv").write_text("Limit,Value,Unit\nMinimum slope,0.1,%\n")
    (tmp_path / "n.md").write_text("# Cover\nMinimum cover is 2 ft.\n")
    assert D.read(tmp_path / "c.csv").chunks[1].text == "Minimum slope | 0.1 | %"
    assert D.read(tmp_path / "n.md").chunks[1].locator == "section 'Cover', line 1"


def test_scanned_pdf_is_flagged_not_guessed(tmp_path):
    from reportlab.pdfgen import canvas
    p = tmp_path / "scan.pdf"
    c = canvas.Canvas(str(p))
    c.rect(100, 100, 200, 200, fill=1)
    c.save()
    d = D.read(p)
    assert d.chunks == [] and "scanned" in d.warnings[0]


def test_unsupported_formats_explain_what_to_do(tmp_path):
    (tmp_path / "old.doc").write_bytes(b"x")
    with pytest.raises(D.DocumentError, match="docx"):
        D.read(tmp_path / "old.doc")


def test_reads_web_pages_and_files_by_link(served):
    page = D.read(f"{served}/payitems/SAMPLE_pay_items.html")
    assert any("990-024-001" in c.text for c in page.chunks)
    xl = D.read(f"{served}/payitems/SAMPLE_pay_items.xlsx")
    assert xl.kind == "xlsx" and any("990-400-048" in c.text for c in xl.chunks)


def test_rejects_non_http_links():
    with pytest.raises(D.DocumentError):
        D.read_url("file:///etc/passwd")


# -------------------------------------------------------------- criteria

def test_table_template_parses_without_ai():
    prof, warnings = profile_from_template(D.read(XLSX))
    assert warnings == []
    got = {(r.id, r.limit, r.canonical, tuple(r.materials), r.min_diam_in, r.max_diam_in) for r in prof.rules}
    assert ("C2", "min_cover_ft", 3.0, ("HDPE",), None, None) in got
    assert ("C7", "max_length_ft", 400.0, (), 24.0, 36.0) in got
    assert len(prof.rules) == 8
    assert all(r.citation.locator.startswith("sheet 'Criteria'") for r in prof.rules)


def test_agent_draft_is_grounded():
    v = validate(load_profile(DRAFT), [D.read(DOCX)])
    assert v["ok"], v["problems"]


def test_same_rules_grounded_against_the_pdf():
    data = draft()
    pdf = D.read(PDF)
    for r in data["rules"]:
        r["citation"]["document"] = PDF.name
        r["citation"]["locator"] = "page 1"
    v = validate(profile_from_dict(data), [pdf])
    assert v["ok"], v["problems"]


@pytest.mark.parametrize("mutate, expect", [
    (lambda r: r.update(value=2.0), "does not appear in the quote"),
    (lambda r: r["citation"].update(quote="minimum cover over RCP shall be 2.0 ft"), "quote not found"),
    (lambda r: r["citation"].update(locator="section '3.3 Slope and Velocity', paragraph 1"), "quote found, but at"),
    (lambda r: r["citation"].update(document="other.pdf"), "was not supplied"),
    (lambda r: r.update(unit="in"), "quote gives the value in 'ft'"),
])
def test_grounding_catches_bad_drafts(mutate, expect):
    data = draft()
    mutate(data["rules"][0])
    v = validate(profile_from_dict(data), [D.read(DOCX)])
    assert not v["ok"]
    assert any(expect in p for p in v["problems"]), v["problems"]


def test_unit_mismatch_in_quote_is_caught():
    data = {"name": "t", "rules": [{"id": "X", "limit": "min_cover_ft", "value": 18, "unit": "ft",
                                    "citation": {"document": "n.md", "locator": "", "quote": "cover of 18 inches"}}]}
    doc = D.Document("n.md", "n.md", "0", "text", [D.Chunk("line 1", "HDPE needs a cover of 18 inches.")])
    v = validate(profile_from_dict(data), [doc])
    assert any("'inches' but the rule says 'ft'" in p for p in v["problems"])


def test_conflicting_rules_are_reported():
    data = draft()
    dup = copy.deepcopy(data["rules"][2])
    dup["id"], dup["value"] = "R3b", 0.2
    data["rules"].append(dup)
    v = validate(profile_from_dict(data), [D.read(DOCX)])
    assert any("same limit and conditions" in p for p in v["problems"])


def test_unknown_limit_or_unit_is_rejected():
    with pytest.raises(CriteriaError, match="unknown limit"):
        profile_from_dict({"rules": [{"limit": "max_spread", "value": 1, "unit": "ft", "citation": {"document": "x"}}]})
    with pytest.raises(CriteriaError, match="doesn't fit"):
        profile_from_dict({"rules": [{"limit": "min_slope_pct", "value": 1, "unit": "ft/s", "citation": {"document": "x"}}]})


def test_checks_use_per_pipe_cited_rules():
    res = run_checks(load(MODEL), load_profile(DRAFT))
    by = {(f.check, f.element): f for f in res["findings"]}
    assert by[("COVER_MIN", "P-5")].limit == 3.0 and by[("COVER_MIN", "P-5")].criterion.startswith("R2:")
    assert by[("COVER_MIN", "P-1")].limit == 1.0 and by[("COVER_MIN", "P-1")].criterion.startswith("R1:")
    assert by[("LENGTH_MAX", "P-3")].criterion.startswith("R7:")
    # the sample criteria have no maximum slope, so that check is reported as not run, not defaulted
    assert res["summary"]["not_checked"]["max_slope_pct"] == ["P-1", "P-2", "P-3", "P-4"]
    assert "DRAFT, not approved" in res["summary"]["criteria_source"]


def test_pipe_with_unknown_material_gets_no_material_rule(tmp_path):
    text = MODEL.read_text().replace('material="HDPE"', 'material=""')
    p = tmp_path / "m.xml"
    p.write_text(text)
    m = load(p)
    res = run_checks(m, load_profile(DRAFT))
    assert "P-5" in res["summary"]["not_checked"]["min_cover_ft"]
    assert any("P-5 (material unknown" in g for g in coverage(load_profile(DRAFT), m)["gaps"])


def test_ambiguous_rules_use_the_conservative_value():
    data = draft()
    extra = copy.deepcopy(data["rules"][0])
    extra["id"], extra["value"] = "R1b", 2.0
    data["rules"].append(extra)
    prof = profile_from_dict(data)
    pipe = load(MODEL).networks["Storm"].pipes["P-1"]
    L = prof.get("min_cover_ft", pipe)
    assert L.value == 2.0 and "ambiguous" in L.note
