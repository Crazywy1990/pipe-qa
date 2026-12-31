"""Turn QA findings into proposed model changes, test them, and apply approved ones.

The loop an agent (or a person) runs:

    run_qa  ->  propose_fixes  ->  engineer approves IDs  ->  apply_fixes  ->  run_qa again

Rules this module keeps:
  * Every proposal is a concrete list of changes (rim, invert, diameter) with
    the old and new value, so a reviewer sees exactly what moves.
  * Each proposal is tested before it is offered: it is applied to a copy of
    the model and QA is re-run, so the proposal reports what it fixes and any
    new findings it creates.
  * Lowering an invert is never done in isolation. The change is carried
    downstream structure by structure until the network is consistent again,
    and the proposal says when that reaches the outfall.
  * Fixes are labeled "mechanical" (bookkeeping with one right answer) or
    "engineering decision" (a design choice with alternatives). Topology
    changes (adding a structure, reversing a pipe) are never automated.
  * Applying writes a NEW LandXML file plus a change log with the approver's
    name, the source file's hash and the QA counts before and after. The
    source file is never modified.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .checks import Criteria, Finding, pipe_geometry, run_checks
from .landxml import LandXMLModel, PipeNetwork, _local

MECHANICAL = "mechanical"
DECISION = "engineering decision"


@dataclass
class Change:
    network: str
    element_type: str  # "structure" or "pipe"
    element: str
    field: str  # "rim", "invert", "diameter_in"
    pipe: str | None  # for "invert": which pipe's invert at this structure
    old: float
    new: float

    def key(self) -> tuple:
        return (self.network, self.element_type, self.element, self.field, self.pipe)

    def describe(self) -> str:
        what = f"invert of {self.pipe} at {self.element}" if self.field == "invert" else f"{self.field} of {self.element}"
        unit = "in" if self.field == "diameter_in" else "ft"
        return f"{what}: {self.old:.2f} -> {self.new:.2f} {unit}"


@dataclass
class Proposal:
    id: str
    finding: dict  # the finding this proposal was made for
    judgment: str
    summary: str
    changes: list[Change] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # filled by what-if
    errors_before: int = 0
    warnings_before: int = 0
    errors_after: int | None = None
    warnings_after: int | None = None
    resolves: list[str] = field(default_factory=list)
    introduces: list[str] = field(default_factory=list)
    also_for: list[str] = field(default_factory=list)  # other findings that produced the same change

    def to_dict(self) -> dict:
        d = asdict(self)
        d["changes"] = [{**asdict(c), "description": c.describe()} for c in self.changes]
        d["automatable"] = bool(self.changes)
        return d


# ----------------------------------------------------------------- helpers

def _floor2(x: float) -> float:
    """Round an elevation DOWN to 0.01 ft (lowering a pipe never leaves it short)."""
    return math.floor(x * 100 + 1e-9) / 100


def required_slope(pipe, c) -> float | None:
    """Smallest slope (ft/ft) meeting both the minimum slope and the self-cleaning velocity that apply to
    this pipe, rounded up to 0.01%. None when no slope or velocity criterion applies."""
    Ls, Lv, Ln = c.get("min_slope_pct", pipe), c.get("min_full_flow_velocity_fps", pipe), c.get("manning_n", pipe)
    if Ls is None and (Lv is None or Ln is None):
        return None
    s = (Ls.value / 100.0) if Ls else 0.0
    diam_ft = pipe.inside_diam_ft
    if diam_ft and pipe.shape == "CircPipe" and Lv and Ln:
        k = (1.486 / Ln.value) * (diam_ft / 4.0) ** (2.0 / 3.0)
        s = max(s, (Lv.value / k) ** 2)
    return math.ceil(s * 10000 - 1e-9) / 10000


class _Work:
    """A working copy of one network that records every change it makes."""

    def __init__(self, net: PipeNetwork, c):
        self.net = copy.deepcopy(net)
        self.c = c
        self.changes: dict[tuple, Change] = {}
        self.notes: list[str] = []

    def _record(self, ch: Change) -> None:
        k = ch.key()
        if k in self.changes:
            self.changes[k].new = ch.new
        else:
            self.changes[k] = ch

    def changed_here(self, struct: str) -> bool:
        return any(k[2] == struct and k[3] == "invert" for k in self.changes)

    def set_invert(self, struct: str, pipe: str, new: float) -> None:
        inv = self.net.structures[struct].invert_for(pipe)
        if abs(inv.elev - new) < 1e-9:
            return
        self._record(Change(self.net.name, "structure", struct, "invert", pipe, inv.elev, new))
        inv.elev = new

    def set_rim(self, struct: str, new: float) -> None:
        s = self.net.structures[struct]
        self._record(Change(self.net.name, "structure", struct, "rim", None, s.rim, new))
        s.rim = new

    def set_diameter(self, pipe: str, new_in: float) -> None:
        p = self.net.pipes[pipe]
        self._record(Change(self.net.name, "pipe", pipe, "diameter_in", None, p.diam_in, new_in))
        p.inside_diam_ft = new_in / 12.0

    def upsize_downstream(self, pipe_name: str, size_in: float, depth: int = 0) -> None:
        """Upsize pipe_name to size_in, then any smaller outlet pipes below it."""
        if depth > len(self.net.pipes) + 1:
            return
        p = self.net.pipes[pipe_name]
        if p.diam_in is not None and p.diam_in >= size_in - 1e-9:
            return
        self.set_diameter(pipe_name, size_in)
        s = self.net.structures[p.end]
        for o in (i for i in s.inverts if i.flow_dir == "out" and i.pipe in self.net.pipes):
            self.upsize_downstream(o.pipe, size_in, depth + 1)

    def regrade_downstream(self, pipe_name: str, depth: int = 0) -> None:
        """Make pipe_name meet its required slope by lowering its downstream end, then
        restore invert continuity at that structure and continue down the network."""
        if depth > len(self.net.pipes) + 1:
            self.notes.append("Stopped cascading: the network may contain a loop.")
            return
        p = self.net.pipes[pipe_name]
        g = pipe_geometry(self.net, p)
        if g is None:
            return
        need = required_slope(p, self.c)
        if need is not None and g["slope"] < need - 1e-12:
            self.set_invert(p.end, p.name, _floor2(g["inv_up"] - need * g["length"]))
            self.restore_continuity(p.end, depth + 1)

    def restore_continuity(self, struct: str, depth: int = 0) -> None:
        s = self.net.structures[struct]
        ins = [i for i in s.inverts if i.flow_dir == "in" and i.pipe in self.net.pipes]
        outs = [i for i in s.inverts if i.flow_dir == "out" and i.pipe in self.net.pipes]
        if not outs:
            if ins and self.changed_here(struct):
                self.notes.append(f"The change reaches {struct}, which has no outlet pipe (outfall or end of model): "
                                  f"check the receiving water or tailwater at the new inverts.")
            return
        low_in = min((i.elev for i in ins), default=None)
        for o in outs:
            # Only follow outlets this change actually moved: a proposal must not
            # quietly "fix" other parts of the network it has no reason to touch.
            if low_in is not None and o.elev > low_in + self.c.get("invert_tolerance_ft").value + 1e-9:
                self.set_invert(struct, o.pipe, _floor2(low_in))
                self.regrade_downstream(o.pipe, depth + 1)


def _apply_to_model(model: LandXMLModel, changes: list[Change]) -> LandXMLModel:
    """A copy of the model with changes applied (surfaces are shared, networks copied)."""
    new = copy.copy(model)
    new.networks = {k: copy.deepcopy(v) for k, v in model.networks.items()}
    for ch in changes:
        net = new.networks[ch.network]
        if ch.field == "rim":
            net.structures[ch.element].rim = ch.new
        elif ch.field == "invert":
            net.structures[ch.element].invert_for(ch.pipe).elev = ch.new
        elif ch.field == "diameter_in":
            net.pipes[ch.element].inside_diam_ft = ch.new / 12.0
    return new


def _fkey(f: dict | Finding) -> str:
    d = f.to_dict() if isinstance(f, Finding) else f
    return f"{d['check']} {d['element']}"


def _net_changes(before: LandXMLModel, after: LandXMLModel) -> list[Change]:
    """Every value that differs between two versions of the same networks, as old -> new changes."""
    out: list[Change] = []
    for name, na in before.networks.items():
        nb = after.networks[name]
        for sname, sa in na.structures.items():
            sb = nb.structures[sname]
            if sa.rim is not None and sb.rim is not None and abs(sa.rim - sb.rim) > 1e-9:
                out.append(Change(name, "structure", sname, "rim", None, sa.rim, sb.rim))
            for inv in sa.inverts:
                new = sb.invert_for(inv.pipe)
                if new is not None and abs(inv.elev - new.elev) > 1e-9:
                    out.append(Change(name, "structure", sname, "invert", inv.pipe, inv.elev, new.elev))
        for pname, pa in na.pipes.items():
            pb = nb.pipes[pname]
            if pa.diam_in is not None and pb.diam_in is not None and abs(pa.diam_in - pb.diam_in) > 1e-9:
                out.append(Change(name, "pipe", pname, "diameter_in", None, pa.diam_in, pb.diam_in))
    return out


def apply_in_order(model: LandXMLModel, props: list["Proposal"], c, network: str | None = None,
                   surface: str | None = None) -> tuple[list[Change], list[str]]:
    """Apply several proposals one after another. Each is recomputed on the model as the previous ones left
    it, so overlapping fixes stay consistent (no merged inverts that leave a pipe flat); a proposal whose
    finding an earlier fix already resolved is skipped. For a single proposal this gives exactly the
    proposal's own changes. Returns the net changes against the original model and a step log."""
    cur, steps = model, []
    for p in props:
        res = run_checks(cur, c, network, surface)
        f = next((x for x in res["findings"] if x.check == p.finding["check"] and x.element == p.finding["element"]
                  and x.network == p.finding["network"]), None)
        if f is None:
            steps.append(f"{p.id}: already resolved by an earlier fix, skipped")
            continue
        _, _, work, _ = _propose_one(cur, f, c, surface)
        if work is None or not work.changes:
            steps.append(f"{p.id}: no automatic change")
            continue
        cur = _apply_to_model(cur, list(work.changes.values()))
        steps.append(f"{p.id}: applied {len(work.changes)} change(s)")
    return _net_changes(model, cur), steps


# ---------------------------------------------------------------- proposals

def _propose_one(model: LandXMLModel, f: Finding, c, surface: str | None) -> tuple[str, str, _Work | None, list[str]]:
    """Return (judgment, summary, work-with-changes or None, notes)."""
    net = model.networks[f.network]
    w = _Work(net, c)
    if f.check == "RIM_SURFACE":
        surf = model.surfaces.get(surface) if surface else (next(iter(model.surfaces.values())) if len(model.surfaces) == 1 else None)
        s = net.structures[f.element]
        ground = surf.elevation_at(s.x, s.y) if surf else None
        if ground is None:
            return MECHANICAL, "Set the rim to the finished surface", None, ["Surface elevation not available here."]
        w.set_rim(f.element, round(ground, 2))
        return MECHANICAL, f"Set rim of {f.element} to the finished surface ({ground:.2f})", w, []

    if f.check == "INVERT_DROP":
        w.restore_continuity(f.element)
        return (MECHANICAL, f"Lower the outlet invert at {f.element} to the lowest inlet invert, then carry the change "
                f"downstream", w, [])

    if f.check in ("SLOPE_MIN", "VELOCITY_MIN"):
        p = net.pipes[f.element]
        need = required_slope(p, c)
        if need is None:
            return DECISION, f"Steepen {f.element}", None, ["No slope or velocity criterion applies to this pipe."]
        w.regrade_downstream(f.element)
        return (DECISION, f"Steepen {f.element} to {need * 100:.2f}% (meets both the minimum slope and the "
                f"self-cleaning velocity) by lowering its downstream end, and carry the change downstream", w,
                ["Alternatives the engineer may prefer: raise the upstream end if cover allows, or resize the pipe "
                 "after a capacity check."])

    if f.check == "COVER_MIN":
        p = net.pipes[f.element]
        min_cover = f.limit  # the limit that produced the finding (per pipe, from its criterion)
        drop = math.ceil((min_cover - f.value) * 100 - 1e-9) / 100
        a, b = net.structures[p.start], net.structures[p.end]
        w.set_invert(p.start, p.name, _floor2(a.invert_for(p.name).elev - drop))
        w.set_invert(p.end, p.name, _floor2(b.invert_for(p.name).elev - drop))
        # The upstream structure's other pipes are not touched: if it has inlets, they now enter above the outlet.
        w.restore_continuity(p.end)
        return (DECISION, f"Lower {f.element} by {drop:.2f} ft at both ends to reach {min_cover:g} ft of cover, "
                f"and carry the change downstream", w,
                ["Alternatives the engineer may prefer: raise the finished grade over the pipe, or use a pipe class / "
                 "protection that the governing manual allows at reduced cover."])

    if f.check == "SIZE_DECREASE":
        s = net.structures[f.element]
        outs = [i for i in s.inverts if i.flow_dir == "out" and i.pipe in net.pipes]
        main_out = min(outs, key=lambda o: o.elev)
        w.upsize_downstream(main_out.pipe, f.value)
        return (DECISION, f"Upsize outlet {main_out.pipe} to {f.value:.0f} in to match the largest inlet, and any "
                f"smaller pipes downstream of it", w,
                ["pipe-qa does not check capacity or HGL: confirm the size with a hydraulic run.",
                 "The wall thickness is kept from the old pipe; set it for the new size and pipe class.",
                 "A larger pipe at the same inverts has less cover; the what-if result below shows whether that is a problem."])

    if f.check == "SLOPE_ADVERSE":
        w.regrade_downstream(f.element)
        return (DECISION, f"Option A: treat the downstream invert of {f.element} as wrong and set it for the required "
                f"slope, carrying the change downstream", w,
                ["Option B (not automated): the pipe was drawn in the wrong direction and should be reversed in the model. "
                 "Only the designer knows which is true."])

    if f.check == "LENGTH_MAX":
        return DECISION, f"Add a structure on {f.element} to break the run", None, [
            "Not automated: adding a structure changes the network layout. Do it in Civil 3D or OpenRoads, then re-run QA."]
    if f.check == "SLOPE_MAX":
        return DECISION, f"Reduce the slope of {f.element}", None, [
            "Not automated: usually solved with a drop structure or by re-routing; a design choice."]
    return DECISION, "Needs the designer's review", None, ["No automatic fix for this check."]


def propose_fixes(model: LandXMLModel, criteria=None, network: str | None = None,
                  surface: str | None = None) -> dict:
    c = criteria or Criteria()
    base = run_checks(model, c, network, surface)
    before = {_fkey(f) for f in base["findings"]}
    props: list[Proposal] = []
    seen: dict[frozenset, Proposal] = {}
    for f in base["findings"]:
        judgment, summary, work, notes = _propose_one(model, f, c, surface)
        sig = frozenset((ch.key(), round(ch.new, 4)) for ch in work.changes.values()) if work and work.changes else None
        if sig is not None and sig in seen:
            seen[sig].also_for.append(_fkey(f))
            continue
        prop = Proposal(f"FIX-{len(props) + 1}", f.to_dict(), judgment, summary,
                        errors_before=base["summary"]["errors"], warnings_before=base["summary"]["warnings"])
        if sig is not None:
            seen[sig] = prop
        prop.notes = notes + ([] if work is None else work.notes)
        if work is not None and work.changes:
            prop.changes = list(work.changes.values())
            after = run_checks(_apply_to_model(model, prop.changes), c, network, surface)
            keys_after = {_fkey(x) for x in after["findings"]}
            prop.errors_after, prop.warnings_after = after["summary"]["errors"], after["summary"]["warnings"]
            prop.resolves = sorted(before - keys_after)
            prop.introduces = sorted(keys_after - before)
        props.append(prop)
    return {"source": str(model.path), "source_sha256": file_sha256(model.path), "qa_summary": base["summary"],
            "proposals": props}


# ------------------------------------------------------------------- apply

def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_landxml(model: LandXMLModel, changes: list[Change], out_path: str | Path) -> None:
    """Write a copy of the source LandXML with the changes applied (values converted back to file units)."""
    tree = ET.parse(model.path)
    root = tree.getroot()
    ns = root.tag[1:].split("}")[0] if root.tag.startswith("{") else ""
    if ns:
        ET.register_namespace("", ns)
    lf, df = model.linear_factor, model.diameter_factor
    by_net: dict[str, ET.Element] = {}
    for el in root.iter():
        if _local(el.tag) == "PipeNetwork":
            by_net[el.get("name", "network")] = el
    for ch in changes:
        net_el = by_net[ch.network]
        if ch.element_type == "structure":
            st = next(e for e in net_el.iter() if _local(e.tag) == "Struct" and e.get("name") == ch.element)
            if ch.field == "rim":
                st.set("elevRim", f"{ch.new / lf:.4f}")
            elif ch.field == "invert":
                inv = next(e for e in st if _local(e.tag) == "Invert" and e.get("refPipe") == ch.pipe)
                inv.set("elev", f"{ch.new / lf:.4f}")
        elif ch.field == "diameter_in":
            pe = next(e for e in net_el.iter() if _local(e.tag) == "Pipe" and e.get("name") == ch.element)
            sec = next(e for e in pe if _local(e.tag) in ("CircPipe", "ElliPipe", "EggPipe", "RectPipe"))
            attr = "diameter" if _local(sec.tag) == "CircPipe" else "height"
            sec.set(attr, f"{(ch.new / 12.0) / df:.4f}")
    tree.write(out_path, encoding="UTF-8", xml_declaration=True)


def plan_apply(model: LandXMLModel, fix_ids: list[str], out_path: str | Path,
               criteria: Criteria | None = None, network: str | None = None, surface: str | None = None) -> dict:
    """Validate a request and return the merged change list, without writing anything."""
    out_path = Path(out_path)
    if not fix_ids:
        raise ValueError("List the proposal IDs to apply (for example ['FIX-1', 'FIX-3'])")
    if out_path.resolve() == Path(model.path).resolve():
        raise ValueError("Refusing to overwrite the source model; choose a new output file")
    if out_path.exists():
        raise ValueError(f"{out_path} already exists; choose a new output file")
    c = criteria or Criteria()
    plan = propose_fixes(model, c, network, surface)
    by_id = {p.id: p for p in plan["proposals"]}
    unknown = [i for i in fix_ids if i not in by_id]
    if unknown:
        raise ValueError(f"Unknown proposal IDs {unknown}. Valid: {sorted(by_id)}")
    not_auto = [i for i in fix_ids if not by_id[i].changes]
    if not_auto:
        raise ValueError(f"{not_auto} have no automatic change (they need work in CAD). Remove them and retry.")
    order = sorted(fix_ids, key=lambda i: int(i.split("-")[1]) if i.split("-")[-1].isdigit() else 0)
    changes, steps = apply_in_order(model, [by_id[i] for i in order], c, network, surface)
    if not changes:
        raise ValueError("The chosen proposals produce no change (their findings are already resolved).")
    return {"plan": plan, "by_id": by_id, "criteria": c, "changes": changes, "steps": steps}


def apply_fixes(model: LandXMLModel, fix_ids: list[str], out_path: str | Path, approved_by: str,
                criteria: Criteria | None = None, network: str | None = None, surface: str | None = None,
                note: str = "", approval_method: str = "named on the command line") -> dict:
    """Apply the approved proposals to a NEW file and write <out>.changes.json next to it."""
    if not approved_by or not approved_by.strip():
        raise ValueError("approved_by is required: name the engineer who approved these changes")
    out_path = Path(out_path)
    pa = plan_apply(model, fix_ids, out_path, criteria, network, surface)
    plan, by_id, c, changes, steps = pa["plan"], pa["by_id"], pa["criteria"], pa["changes"], pa["steps"]
    write_landxml(model, changes, out_path)

    from . import landxml as _lx
    after = run_checks(_lx.load(out_path), c, network, surface)
    log = {
        "approved_by": approved_by.strip(),
        "approval_method": approval_method,
        "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": note,
        "source_file": str(model.path),
        "source_sha256": plan["source_sha256"],
        "output_file": str(out_path),
        "output_sha256": file_sha256(out_path),
        "criteria_source": c.source,
        "applied_fixes": [{"id": i, "summary": by_id[i].summary, "judgment": by_id[i].judgment,
                     "finding": by_id[i].finding["message"]} for i in fix_ids],
        "steps": steps,
        "changes": [{**asdict(ch), "description": ch.describe()} for ch in changes],
        "qa_before": {"errors": plan["qa_summary"]["errors"], "warnings": plan["qa_summary"]["warnings"]},
        "qa_after": {"errors": after["summary"]["errors"], "warnings": after["summary"]["warnings"]},
        "remaining_findings": [f.to_dict() for f in after["findings"]],
    }
    log_path = out_path.with_name(out_path.name + ".changes.json")
    log_path.write_text(json.dumps(log, indent=2))
    log["change_log"] = str(log_path)
    return log
