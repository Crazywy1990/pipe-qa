"""Compare two versions of a drainage model and say exactly why quantities changed.

The comparison is computed, not written by a model: every quantity change is
broken into the elements that caused it (added, removed, resized, re-routed,
length changed), and the parts always add up to the total. An agent can then
explain the change in plain words from this structure, citing elements.
"""
from __future__ import annotations

from .checks import pipe_geometry, run_checks
from .landxml import LandXMLModel
from .qto import PayItem, pipe_key, pipe_length, quantities, struct_key

TOL_ELEV = 0.005
TOL_LEN = 0.05
TOL_XY = 0.10


def _pipes(model: LandXMLModel, network: str | None):
    nets = [model.networks[network]] if network else list(model.networks.values())
    return {(n.name, p.name): (n, p) for n in nets for p in n.pipes.values()}


def _structs(model: LandXMLModel, network: str | None):
    nets = [model.networks[network]] if network else list(model.networks.values())
    return {(n.name, s.name): (n, s) for n in nets for s in n.structures.values()}


def _pipe_state(net, p) -> dict:
    g = pipe_geometry(net, p)
    return {"diam_in": p.diam_in, "material": p.material, "shape": p.shape, "from": p.start, "to": p.end,
            "length_ft": pipe_length(net, p), "invert_up": None if g is None else g["inv_up"],
            "invert_down": None if g is None else g["inv_down"], "group": pipe_key(p)[0], "label": pipe_key(p)[1]}


def compare(a: LandXMLModel, b: LandXMLModel, network: str | None = None, items: list[PayItem] | None = None,
            criteria=None, surface: str | None = None) -> dict:
    pa, pb = _pipes(a, network), _pipes(b, network)
    sa, sb = _structs(a, network), _structs(b, network)

    # match renamed pipes by their end structures
    renamed = {}
    only_a = [k for k in pa if k not in pb]
    only_b = [k for k in pb if k not in pa]
    for ka in list(only_a):
        na, p = pa[ka]
        for kb in list(only_b):
            nb, q = pb[kb]
            if (p.start, p.end) == (q.start, q.end) and na.name == nb.name:
                renamed[ka] = kb
                only_a.remove(ka)
                only_b.remove(kb)
                break

    pipe_changes, contributions = [], []
    def contrib(group, label, unit, delta, element, reason):
        if abs(delta) > 1e-9:
            contributions.append({"group": group, "label": label, "unit": unit, "delta": delta,
                                  "element": element, "reason": reason})

    for ka in only_a:
        n, p = pa[ka]
        st = _pipe_state(n, p)
        pipe_changes.append({"pipe": p.name, "change": "removed", "before": st})
        contrib(st["group"], st["label"], "LF", -st["length_ft"], p.name, "pipe removed")
    for kb in only_b:
        n, p = pb[kb]
        st = _pipe_state(n, p)
        pipe_changes.append({"pipe": p.name, "change": "added", "after": st})
        contrib(st["group"], st["label"], "LF", st["length_ft"], p.name, "pipe added")
    pairs = [(k, k) for k in pa if k in pb] + list(renamed.items())
    for ka, kb in pairs:
        before, after = _pipe_state(*pa[ka]), _pipe_state(*pb[kb])
        name = pa[ka][1].name if ka == kb else f"{pa[ka][1].name} -> {pb[kb][1].name}"
        fields = {}
        for f, tol in (("diam_in", 1e-6), ("length_ft", TOL_LEN), ("invert_up", TOL_ELEV), ("invert_down", TOL_ELEV)):
            x, y = before[f], after[f]
            if (x is None) != (y is None) or (x is not None and abs(x - y) > tol):
                fields[f] = {"before": x, "after": y}
        for f in ("material", "shape", "from", "to"):
            if before[f] != after[f]:
                fields[f] = {"before": before[f], "after": after[f]}
        if ka != kb:
            fields["name"] = {"before": pa[ka][1].name, "after": pb[kb][1].name}
        if fields:
            pipe_changes.append({"pipe": name, "change": "changed", "fields": fields})
        if before["group"] != after["group"]:
            why = []
            if "diam_in" in fields:
                why.append(f"resized {before['diam_in']:g} -> {after['diam_in']:g} in")
            if "material" in fields:
                why.append(f"material {before['material']} -> {after['material']}")
            if "shape" in fields:
                why.append(f"shape {before['shape']} -> {after['shape']}")
            if "from" in fields or "to" in fields:
                why.append(f"re-routed {before['from']}-{before['to']} -> {after['from']}-{after['to']}")
            if "length_ft" in fields:
                why.append(f"length {before['length_ft']:.1f} -> {after['length_ft']:.1f} ft")
            reason = ", ".join(why) or "changed group"
            contrib(before["group"], before["label"], "LF", -before["length_ft"], name, reason)
            contrib(after["group"], after["label"], "LF", after["length_ft"], name, reason)
        elif "length_ft" in fields:
            d = after["length_ft"] - before["length_ft"]
            why = f"length {before['length_ft']:.1f} -> {after['length_ft']:.1f} ft"
            if "from" in fields or "to" in fields:
                why = f"re-routed {before['from']}-{before['to']} -> {after['from']}-{after['to']}, " + why
            contrib(after["group"], after["label"], "LF", d, name, why)

    struct_changes = []
    for k in sa:
        if k not in sb:
            n, s = sa[k]
            g, label = struct_key(s)
            struct_changes.append({"structure": s.name, "change": "removed", "type": s.type_label})
            contrib(g, label, "EA", -1, s.name, "structure removed")
    for k in sb:
        if k not in sa:
            n, s = sb[k]
            g, label = struct_key(s)
            struct_changes.append({"structure": s.name, "change": "added", "type": s.type_label})
            contrib(g, label, "EA", 1, s.name, "structure added")
    for k in sa:
        if k in sb:
            s, t = sa[k][1], sb[k][1]
            fields = {}
            for f in ("rim", "sump"):
                x, y = getattr(s, f), getattr(t, f)
                if (x is None) != (y is None) or (x is not None and abs(x - y) > TOL_ELEV):
                    fields[f] = {"before": x, "after": y}
            moved = ((t.x - s.x) ** 2 + (t.y - s.y) ** 2) ** 0.5
            if moved > TOL_XY:
                fields["moved_ft"] = round(moved, 2)
            if s.type_label != t.type_label:
                fields["type"] = {"before": s.type_label, "after": t.type_label}
                ga, la = struct_key(s)
                gb, lb = struct_key(t)
                contrib(ga, la, "EA", -1, s.name, f"type changed to {t.type_label}")
                contrib(gb, lb, "EA", 1, s.name, f"type changed from {s.type_label}")
            if fields:
                struct_changes.append({"structure": s.name, "change": "changed", "fields": fields})

    qa_, qb_ = {g.key: g for g in quantities(a, network)}, {g.key: g for g in quantities(b, network)}
    qty = []
    for key in sorted(set(qa_) | set(qb_)):
        x = qa_[key].quantity if key in qa_ else 0.0
        y = qb_[key].quantity if key in qb_ else 0.0
        g = qb_.get(key) or qa_.get(key)
        parts = [c for c in contributions if c["group"] == key]
        if abs(y - x) > 1e-6 or parts:
            qty.append({"group": key, "label": g.label, "unit": g.unit, "before": round(x, 2), "after": round(y, 2),
                        "delta": round(y - x, 2), "because": [{**c, "delta": round(c["delta"], 2)} for c in parts],
                        "explained": round(sum(c["delta"] for c in parts), 2)})

    pay = []
    if items:
        for it in items:
            rows = [q for q in qty if it.matches(qb_.get(q["group"]) or qa_.get(q["group"]))]
            if rows and (any(abs(r["delta"]) > 1e-9 for r in rows) or any(r["because"] for r in rows)):
                pay.append({"item": it.item, "description": it.description, "unit": it.unit,
                            "before": round(sum(r["before"] for r in rows), 2),
                            "after": round(sum(r["after"] for r in rows), 2),
                            "delta": round(sum(r["delta"] for r in rows), 2),
                            "because": [c for r in rows for c in r["because"]]})

    ra, rb = run_checks(a, criteria, network, surface), run_checks(b, criteria, network, surface)
    ka = {(f.check, f.element) for f in ra["findings"]}
    kb = {(f.check, f.element) for f in rb["findings"]}
    qa_result = {"before": {"errors": ra["summary"]["errors"], "warnings": ra["summary"]["warnings"]},
                 "after": {"errors": rb["summary"]["errors"], "warnings": rb["summary"]["warnings"]},
                 "resolved": sorted(f"{c} {e}" for c, e in ka - kb),
                 "new": sorted(f"{c} {e}" for c, e in kb - ka)}

    return {"version_a": str(a.path), "version_b": str(b.path),
            "pipes": pipe_changes, "structures": struct_changes, "quantities": qty, "pay_items": pay, "qa": qa_result}


def _fmt_field(k, v) -> str:
    if isinstance(v, dict) and "before" in v:
        b, a = v["before"], v["after"]
        if isinstance(b, float) and isinstance(a, float):
            return f"{k} {b:.2f} -> {a:.2f}"
        return f"{k} {b} -> {a}"
    return f"{k} {v}"


def summary_text(d: dict) -> str:
    """A plain, deterministic summary (the agent can write a better one from the same data)."""
    lines = [f"Comparing {d['version_a']} -> {d['version_b']}", "", "QUANTITY CHANGES"]
    rows = d["pay_items"] or d["quantities"]
    shown = 0
    for r in rows:
        if abs(r["delta"]) < 1e-9 and not r["because"]:
            continue
        shown += 1
        name = f"{r['item']} {r['description']}" if "item" in r else r["label"]
        net = " (no net change)" if abs(r["delta"]) < 1e-9 else f" ({r['delta']:+g})"
        lines.append(f"{name}: {r['before']:g} -> {r['after']:g} {r['unit']}{net}")
        for c in r["because"]:
            lines.append(f"    {c['delta']:+g} {c['unit']}  {c['element']}: {c['reason']}")
    if not shown:
        lines.append("    none")
    if d["pipes"]:
        lines += ["", "PIPE CHANGES"]
        for p in d["pipes"]:
            if p["change"] == "changed":
                lines.append(f"    {p['pipe']}: " + ", ".join(_fmt_field(k, v) for k, v in p["fields"].items()))
            else:
                lines.append(f"    {p['pipe']}: {p['change']}")
    if d["structures"]:
        lines += ["", "STRUCTURE CHANGES"]
        for x in d["structures"]:
            if x["change"] == "changed":
                lines.append(f"    {x['structure']}: " + ", ".join(_fmt_field(k, v) for k, v in x["fields"].items()))
            else:
                lines.append(f"    {x['structure']}: {x['change']} ({x['type']})")
    if d["qa"]:
        q = d["qa"]
        lines += ["", f"QA: errors {q['before']['errors']} -> {q['after']['errors']}, warnings "
                      f"{q['before']['warnings']} -> {q['after']['warnings']}",
                  f"    resolved: {', '.join(q['resolved']) or 'none'}", f"    new: {', '.join(q['new']) or 'none'}"]
    return "\n".join(lines)
