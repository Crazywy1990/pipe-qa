"""Check a CAD re-export against the approved change log.

After apply_fixes, the designer makes the approved changes in Civil 3D or
OpenRoads by hand and exports LandXML again. verify_changes then answers:

  1. Is the "before" file the one the change log was made from? (SHA-256)
  2. Was every approved change made? Each is reported as made, not made (still
     the old value), a different value (a typo or a CAD rule adjusted it), or
     missing (the element isn't in the export, e.g. renamed or deleted).
  3. Did anything else change? Everything else that differs between the two
     exports is listed for the engineer to review. Legitimate CAD-only work
     (adding a structure for a long run) shows up here, as do accidental edits
     and values a CAD rule moved on its own (sumps that follow inverts).
  4. Is QA clean on the new export, and are the only findings left the ones the
     change log expected?
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .checks import run_checks
from .landxml import LandXMLModel

TOL_XY = 0.10


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _value(model: LandXMLModel, ch: dict):
    net = model.networks.get(ch["network"])
    if net is None:
        return None, f"network '{ch['network']}' not in the export"
    if ch["element_type"] == "structure":
        s = net.structures.get(ch["element"])
        if s is None:
            return None, f"structure {ch['element']} not in the export"
        if ch["field"] == "rim":
            return s.rim, None
        inv = s.invert_for(ch["pipe"])
        if inv is None:
            return None, f"{ch['element']} has no invert for pipe {ch['pipe']} in the export"
        return inv.elev, None
    p = net.pipes.get(ch["element"])
    if p is None:
        return None, f"pipe {ch['element']} not in the export"
    return p.diam_in, None


def _describe(ch: dict) -> str:
    if ch["field"] == "invert":
        return f"invert of {ch['pipe']} at {ch['element']}"
    if ch["field"] == "rim":
        return f"rim of {ch['element']}"
    return f"diameter of {ch['element']}"


def _other_changes(before: LandXMLModel, after: LandXMLModel, approved: set, tol: float) -> list[dict]:
    out = []
    for name in sorted(set(before.networks) | set(after.networks)):
        a, b = before.networks.get(name), after.networks.get(name)
        if a is None or b is None:
            out.append({"network": name, "element": name, "what": "network " + ("added" if a is None else "removed")})
            continue
        for s in sorted(set(a.structures) | set(b.structures)):
            sa, sb = a.structures.get(s), b.structures.get(s)
            if sa is None:
                out.append({"network": name, "element": s, "what": f"structure added ({sb.type_label})"})
                continue
            if sb is None:
                out.append({"network": name, "element": s, "what": "structure removed"})
                continue
            if sa.rim is not None and sb.rim is not None and abs(sa.rim - sb.rim) > tol \
                    and (name, "structure", s, "rim", None) not in approved:
                out.append({"network": name, "element": s, "what": f"rim {sa.rim:.2f} -> {sb.rim:.2f}"})
            if sa.sump is not None and sb.sump is not None and abs(sa.sump - sb.sump) > tol:
                out.append({"network": name, "element": s, "what": f"sump {sa.sump:.2f} -> {sb.sump:.2f}"})
            moved = ((sb.x - sa.x) ** 2 + (sb.y - sa.y) ** 2) ** 0.5
            if moved > TOL_XY:
                out.append({"network": name, "element": s, "what": f"moved {moved:.2f} ft"})
            if sa.type_label != sb.type_label:
                out.append({"network": name, "element": s, "what": f"type {sa.type_label} -> {sb.type_label}"})
            for inv in sb.inverts:
                old = sa.invert_for(inv.pipe)
                if old is None:
                    if inv.pipe in a.pipes:  # pipe existed but now connects here: re-routed
                        out.append({"network": name, "element": s, "what": f"now connects {inv.pipe}"})
                    continue
                if abs(old.elev - inv.elev) > tol and (name, "structure", s, "invert", inv.pipe) not in approved:
                    out.append({"network": name, "element": s,
                                "what": f"invert of {inv.pipe} {old.elev:.2f} -> {inv.elev:.2f}"})
        for p in sorted(set(a.pipes) | set(b.pipes)):
            pa, pb = a.pipes.get(p), b.pipes.get(p)
            if pa is None:
                out.append({"network": name, "element": p, "what": f"pipe added ({pb.start} -> {pb.end})"})
                continue
            if pb is None:
                out.append({"network": name, "element": p, "what": "pipe removed"})
                continue
            if pa.diam_in is not None and pb.diam_in is not None and abs(pa.diam_in - pb.diam_in) > 1e-6 \
                    and (name, "pipe", p, "diameter_in", None) not in approved:
                out.append({"network": name, "element": p, "what": f"diameter {pa.diam_in:g} -> {pb.diam_in:g} in"})
            if (pa.material or "") != (pb.material or ""):
                out.append({"network": name, "element": p, "what": f"material {pa.material} -> {pb.material}"})
            if pa.shape != pb.shape:
                out.append({"network": name, "element": p, "what": f"shape {pa.shape} -> {pb.shape}"})
            if (pa.start, pa.end) != (pb.start, pb.end):
                out.append({"network": name, "element": p,
                            "what": f"re-routed {pa.start}-{pa.end} -> {pb.start}-{pb.end}"})
    return out


def verify(log: dict, before: LandXMLModel, after: LandXMLModel, criteria=None, tolerance_ft: float = 0.005,
           network: str | None = None, surface: str | None = None) -> dict:
    problems: list[str] = []
    before_sha = _sha(before.path)
    source_ok = before_sha == log.get("source_sha256")
    if not source_ok:
        problems.append("The 'before' file is not the file this change log was made from (different SHA-256), so "
                        "the comparison would be against the wrong baseline.")

    approved_rows, approved_keys, touched = [], set(), set()
    for ch in log.get("changes", []):
        key = (ch["network"], ch["element_type"], ch["element"], ch["field"], ch.get("pipe"))
        approved_keys.add(key)
        touched.add((ch["network"], ch["element"]))
        if ch.get("pipe"):
            touched.add((ch["network"], ch["pipe"]))
        tol = 1e-6 if ch["field"] == "diameter_in" else tolerance_ft
        actual, missing = _value(after, ch)
        if missing:
            status = "missing"
        elif actual is None:
            status, missing = "missing", "value not in the export"
        elif abs(actual - ch["new"]) <= tol + 1e-9:
            status = "made"
        elif abs(actual - ch["old"]) <= tol + 1e-9:
            status = "not made"
        else:
            status = "different value"
        approved_rows.append({"change": _describe(ch), "approved": f"{ch['old']:.2f} -> {ch['new']:.2f}",
                              "in_export": None if actual is None else round(actual, 3), "status": status,
                              **({"note": missing} if missing else {})})
    not_done = [r for r in approved_rows if r["status"] != "made"]
    if not_done:
        problems.append(f"{len(not_done)} approved change(s) are not in the export as approved.")

    other = _other_changes(before, after, approved_keys, tolerance_ft)
    for o in other:
        o["related_to_approved"] = (o["network"], o["element"]) in touched
        if o["what"].startswith("sump") and o["related_to_approved"]:
            o["note"] = "CAD structure rules often move a sump when its inverts change"

    qa = run_checks(after, criteria, network, surface)
    expected = {(f["check"], f["element"]) for f in log.get("remaining_findings", [])}
    found = {(f.check, f.element) for f in qa["findings"]}
    unexpected = sorted(f"{c} {e}" for c, e in found - expected)
    qa_part = {"errors": qa["summary"]["errors"], "warnings": qa["summary"]["warnings"],
               "expected_remaining": sorted(f"{c} {e}" for c, e in expected),
               "unexpected_findings": unexpected,
               "expected_but_gone": sorted(f"{c} {e}" for c, e in expected - found),
               "findings": [f.to_dict() for f in qa["findings"]]}

    if not source_ok:
        verdict = "cannot verify"
    elif not_done:
        verdict = "does not match the approved changes"
    elif other:
        verdict = "all approved changes made; other changes to review"
    else:
        verdict = "matches the approved changes"
    return {
        "verdict": verdict,
        "ok": source_ok and not not_done and not unexpected,
        "change_log_approved_by": log.get("approved_by"),
        "before_file": str(before.path), "before_matches_log": source_ok,
        "export_file": str(after.path), "export_sha256": _sha(after.path),
        "tolerance_ft": tolerance_ft,
        "approved_changes": approved_rows,
        "other_changes": other,
        "qa": qa_part,
        "problems": problems + ([f"QA found {len(unexpected)} finding(s) the change log didn't expect."]
                                if unexpected else []),
    }


def load_log(path: str | Path) -> dict:
    data = json.loads(Path(path).read_text())
    if "changes" not in data or "source_sha256" not in data:
        raise ValueError(f"{Path(path).name} is not a pipe-qa change log (no 'changes' / 'source_sha256')")
    return data


def summary_text(r: dict) -> str:
    lines = [f"VERDICT: {r['verdict']}", ""]
    if not r["before_matches_log"]:
        lines.append("!! The 'before' file is not the one the change log was made from.")
    lines.append(f"Approved changes (approved by {r['change_log_approved_by']}):")
    for a in r["approved_changes"]:
        mark = "ok" if a["status"] == "made" else "!!"
        got = "" if a["status"] == "made" else f"   export has {a['in_export']}" if a["in_export"] is not None else ""
        note = f"   ({a['note']})" if a.get("note") else ""
        lines.append(f"  {mark} {a['change']}: {a['approved']}  [{a['status']}]{got}{note}")
    if r["other_changes"]:
        lines += ["", "Other changes in the export (not in the change log), for the engineer to review:"]
        for o in r["other_changes"]:
            rel = " [on an element you changed]" if o["related_to_approved"] else ""
            note = f" - {o['note']}" if o.get("note") else ""
            lines.append(f"  ?? {o['element']}: {o['what']}{rel}{note}")
    q = r["qa"]
    lines += ["", f"QA on the export: {q['errors']} errors, {q['warnings']} warnings"]
    if q["unexpected_findings"]:
        lines.append("  !! not expected by the change log: " + ", ".join(q["unexpected_findings"]))
    if q["expected_remaining"]:
        lines.append("  expected to remain: " + ", ".join(q["expected_remaining"]))
    if q["expected_but_gone"]:
        lines.append("  resolved in CAD since: " + ", ".join(q["expected_but_gone"]))
    return "\n".join(lines)
