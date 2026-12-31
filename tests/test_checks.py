import importlib.util
import math
from pathlib import Path

import pytest

from pipeqa import Criteria, load, run_checks
from pipeqa.checks import full_flow_velocity_fps
from pipeqa.landxml import LandXMLError

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("make_sample", ROOT / "examples" / "make_sample.py")
ms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ms)

PLANTED = {
    ("COVER_MIN", "P-1"), ("SLOPE_MIN", "P-2"), ("VELOCITY_MIN", "P-2"), ("LENGTH_MAX", "P-3"),
    ("SLOPE_ADVERSE", "P-5"), ("SIZE_DECREASE", "S-2"), ("INVERT_DROP", "S-3"), ("RIM_SURFACE", "S-4"),
}

# The same layout with every defect fixed: no swale, good slopes, sizes, inverts and rims.
CLEAN_STRUCTS = {"S-1": (100, 200, 0.0), "S-2": (300, 200, 0.0), "S-3": (500, 200, 0.0),
                 "S-4": (850, 200, 0.0), "S-5": (300, 400, 0.0), "S-6": (300, 600, 0.0)}
CLEAN_PIPES = {
    "P-1": ("S-1", "S-2", 18, 2.5, 14.00, 13.00),
    "P-2": ("S-2", "S-3", 30, 3.5, 12.80, 11.80),
    "P-3": ("S-3", "S-4", 30, 3.5, 11.70, 10.00),
    "P-4": ("S-5", "S-2", 24, 3.0, 14.00, 12.90),
    "P-5": ("S-6", "S-5", 18, 2.5, 15.00, 14.20),
}


def plane(e, n):
    return 20.0 - 0.004 * e + 0.002 * (n - 200.0)


def write(tmp_path, name="m.xml", **kw):
    p = tmp_path / name
    p.write_text(ms.build(**kw))
    return p


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    return load(write(tmp_path_factory.mktemp("s")))


def keys(result):
    return {(f.check, f.element) for f in result["findings"]}


def test_finds_exactly_the_planted_defects(sample):
    assert keys(run_checks(sample)) == PLANTED


def test_clean_network_has_no_findings(tmp_path):
    m = load(write(tmp_path, structs=CLEAN_STRUCTS, pipes=CLEAN_PIPES, ground_fn=plane))
    res = run_checks(m)
    assert res["findings"] == [], [f.message for f in res["findings"]]


def test_cover_minimum_is_exact_at_swale_bottom(sample):
    f = next(f for f in run_checks(sample)["findings"] if f.check == "COVER_MIN")
    # ground at E=200: 20 - 0.8 - 3.0 = 16.2 ; crown: invert 13.5 + 1.5 ft + 2.5 in wall
    expected = 16.2 - (13.5 + 1.5 + 2.5 / 12)
    assert f.value == pytest.approx(expected, abs=1e-3)
    assert f.distance_along_ft == pytest.approx(100.0, abs=1e-6)


def test_cover_low_point_between_tin_vertices(tmp_path):
    # Diagonal pipe across a 10-ft grid: low point falls between vertices and must still be found.
    structs = {"A": (101, 103, 0.0), "B": (299, 291, 0.0)}
    pipes = {"P": ("A", "B", 18, 2.5, 14.0, 13.0)}
    m = load(write(tmp_path, structs=structs, pipes=pipes, ground_fn=ms.ground))
    surf, net = m.surfaces["FG"], m.networks["Storm"]
    a, b = net.structures["A"], net.structures["B"]
    # brute-force reference: very fine sampling
    best = min(
        surf.elevation_at(a.x + t * (b.x - a.x), a.y + t * (b.y - a.y))
        - (14.0 + t * (13.0 - 14.0) + 1.5 + 2.5 / 12)
        for t in (i / 20000 for i in range(20001))
    )
    res = run_checks(m, Criteria(min_cover_ft=10.0))  # force a finding to read the minimum
    f = next(f for f in res["findings"] if f.check == "COVER_MIN")
    assert f.value <= best + 1e-6
    assert f.value == pytest.approx(best, abs=2e-3)


def test_velocity_matches_hand_calculation():
    # 24-in pipe at 0.05%, n = 0.012
    v = full_flow_velocity_fps(2.0, 0.0005, 0.012)
    assert v == pytest.approx((1.486 / 0.012) * 0.5 ** (2 / 3) * math.sqrt(0.0005), rel=1e-12)
    assert v == pytest.approx(1.744, abs=1e-3)


def test_metric_file_gives_same_findings(tmp_path):
    m = load(write(tmp_path, metric=True))
    assert m.linear_unit == "meter" and m.diameter_unit == "millimeter"
    assert keys(run_checks(m)) == PLANTED
    p2 = m.networks["Storm"].pipes["P-2"]
    assert p2.diam_in == pytest.approx(24.0, abs=1e-6)


def test_missing_invert_is_reported_not_crashing(tmp_path):
    p = write(tmp_path)
    text = p.read_text().replace('<Invert elev="12.7000" flowDir="in" refPipe="P-2"/>', "")
    assert text != p.read_text()
    p.write_text(text)
    res = run_checks(load(p))
    assert ("DATA_MISSING", "P-2") in keys(res)
    assert not any(f.element == "P-2" and f.check.startswith("SLOPE") for f in res["findings"])


def test_criteria_file_changes_limits(tmp_path):
    crit = tmp_path / "c.yaml"
    crit.write_text("min_slope_pct: 0.04\nmin_full_flow_velocity_fps: 1.5\n")
    res = run_checks(load(write(tmp_path)), Criteria.load(crit))
    assert ("SLOPE_MIN", "P-2") not in keys(res)
    assert ("VELOCITY_MIN", "P-2") not in keys(res)
    assert res["summary"]["criteria_source"] == str(crit)


def test_criteria_rejects_unknown_keys(tmp_path):
    crit = tmp_path / "c.yaml"
    crit.write_text("min_cover: 2\n")
    with pytest.raises(ValueError, match="Unknown criteria keys"):
        Criteria.load(crit)


def test_rejects_non_landxml(tmp_path):
    p = tmp_path / "x.xml"
    p.write_text("<Project/>")
    with pytest.raises(LandXMLError):
        load(p)


def test_without_surface_cover_uses_rims(tmp_path):
    text = ms.build()
    start, end = text.index("<Surfaces>"), text.index("</Surfaces>") + len("</Surfaces>")
    p = tmp_path / "nosurf.xml"
    p.write_text(text[:start] + text[end:])
    res = run_checks(load(p))
    assert res["summary"]["surface_used"] is None
    # rims are on the smooth plane, so the swale is invisible and P-1 cover passes
    assert ("COVER_MIN", "P-1") not in keys(res)
    assert not any(f.check == "RIM_SURFACE" for f in res["findings"])
