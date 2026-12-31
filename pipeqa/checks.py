"""Deterministic QA checks for a storm pipe network.

Every check is plain arithmetic on the model, so the same file and the same
criteria always give the same findings. The limits live in a YAML criteria
file so a project can match its own agency manual without code changes.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from .landxml import LandXMLModel, PipeNetwork, Pipe
from .surface import TinSurface

# What each check means, in words an engineer or an agent can cite.
CHECKS: dict[str, dict] = {
    "COVER_MIN": {
        "severity": "error",
        "rule": "Cover from finished surface to the outside top of pipe must be at least min_cover_ft "
                "everywhere along the pipe, not only at the structures. Cover is evaluated at every point "
                "where the pipe crosses a surface triangle edge, which finds the exact minimum.",
        "criteria": ["min_cover_ft"],
    },
    "SLOPE_MIN": {
        "severity": "error",
        "rule": "Pipe slope (upstream invert - downstream invert) / length must be at least min_slope_pct.",
        "criteria": ["min_slope_pct"],
    },
    "SLOPE_MAX": {
        "severity": "warning",
        "rule": "Pipe slope must not exceed max_slope_pct without a reason (scour, anchoring).",
        "criteria": ["max_slope_pct"],
    },
    "SLOPE_ADVERSE": {
        "severity": "error",
        "rule": "The downstream (refEnd) invert is higher than the upstream (refStart) invert: the pipe "
                "slopes against its drawn flow direction. Either the inverts or the direction are wrong.",
        "criteria": [],
    },
    "VELOCITY_MIN": {
        "severity": "warning",
        "rule": "Full-flow velocity by Manning's equation, V = (1.486/n) R^(2/3) S^(1/2) with R = D/4, "
                "must be at least min_full_flow_velocity_fps so the pipe is self-cleaning.",
        "criteria": ["min_full_flow_velocity_fps", "manning_n"],
    },
    "LENGTH_MAX": {
        "severity": "warning",
        "rule": "Distance between structures must not exceed the maximum for the pipe size "
                "(max_length_by_diameter), so the run stays maintainable.",
        "criteria": ["max_length_ft"],
    },
    "SIZE_DECREASE": {
        "severity": "error",
        "rule": "The outlet pipe at a structure must not be smaller than any pipe flowing into it.",
        "criteria": [],
    },
    "INVERT_DROP": {
        "severity": "error",
        "rule": "The outlet invert at a structure must not be higher than the lowest inlet invert "
                "(plus invert_tolerance_ft).",
        "criteria": ["invert_tolerance_ft"],
    },
    "RIM_SURFACE": {
        "severity": "warning",
        "rule": "Structure rim elevation should match the finished surface at the structure within "
                "rim_surface_tolerance_ft (rims not set to the surface are a common model error).",
        "criteria": ["rim_surface_tolerance_ft"],
    },
    "MULTIPLE_OUTLETS": {
        "severity": "warning",
        "rule": "A structure has more than one outlet pipe. Confirm this is intended (a split or overflow).",
        "criteria": [],
    },
    "DATA_MISSING": {
        "severity": "error",
        "rule": "Data needed for a check is missing (an invert, a diameter or a referenced structure), "
                "so that check could not run for this element.",
        "criteria": [],
    },
}


@dataclass
class Criteria:
    min_cover_ft: float = 1.5
    min_slope_pct: float = 0.10
    max_slope_pct: float = 10.0
    min_full_flow_velocity_fps: float = 2.5
    manning_n: float = 0.012
    max_length_by_diameter: list[dict] = field(default_factory=lambda: [
        {"max_diam_in": 18, "max_length_ft": 300},
        {"max_diam_in": 36, "max_length_ft": 400},
        {"max_diam_in": 9999, "max_length_ft": 500},
    ])
    invert_tolerance_ft: float = 0.0
    rim_surface_tolerance_ft: float = 0.10
    source: str = "built-in example values"

    @classmethod
    def load(cls, path: str | Path | None) -> "Criteria":
        if path is None:
            return cls()
        data = yaml.safe_load(Path(path).read_text()) or {}
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"Unknown criteria keys in {path}: {sorted(unknown)}")
        crit = cls(**data)
        crit.source = crit.source if "source" in data else str(path)
        return crit

    def get(self, limit: str, pipe=None):
        """Same interface as a criteria profile: a cited limit, or None if it doesn't apply."""
        from .criteria_profile import Limit
        if limit == "max_length_ft":
            if pipe is None or pipe.diam_in is None:
                return None
            v = self.max_length_for(pipe.diam_in)
            return None if v is None else Limit(v, self.source)
        return Limit(float(getattr(self, limit)), self.source)

    def max_length_for(self, diam_in: float) -> float | None:
        for row in sorted(self.max_length_by_diameter, key=lambda r: r["max_diam_in"]):
            if diam_in <= row["max_diam_in"] + 1e-9:
                return float(row["max_length_ft"])
        return None


@dataclass
class Finding:
    check: str
    severity: str
    network: str
    element_type: str  # "pipe" or "structure"
    element: str
    message: str
    value: float | None = None
    limit: float | None = None
    unit: str = ""
    easting: float | None = None
    northing: float | None = None
    distance_along_ft: float | None = None
    criterion: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("value", "limit", "easting", "northing", "distance_along_ft"):
            if d[k] is not None:
                d[k] = round(d[k], 3)
        return d


def _finding(check: str, net: PipeNetwork, etype: str, name: str, msg: str, **kw) -> Finding:
    if not kw.get("criterion") and not CHECKS[check]["criteria"]:
        kw["criterion"] = "consistency check (no design criterion needed)"
    return Finding(check, CHECKS[check]["severity"], net.name, etype, name, msg, **kw)


def full_flow_velocity_fps(diam_ft: float, slope: float, n: float) -> float:
    r = diam_ft / 4.0
    return (1.486 / n) * r ** (2.0 / 3.0) * math.sqrt(slope)


def pipe_geometry(net: PipeNetwork, pipe: Pipe) -> dict | None:
    """Upstream/downstream inverts, length and slope, or None if data is missing."""
    a, b = net.structures.get(pipe.start), net.structures.get(pipe.end)
    if a is None or b is None:
        return None
    ia, ib = a.invert_for(pipe.name), b.invert_for(pipe.name)
    if ia is None or ib is None:
        return None
    length = pipe.length_attr_ft or net.plan_length_ft(pipe)
    if length <= 0:
        return None
    return {"up": a, "down": b, "inv_up": ia.elev, "inv_down": ib.elev, "length": length,
            "slope": (ia.elev - ib.elev) / length}


def _limit(c, name: str, pipe, skipped: dict | None):
    L = c.get(name, pipe)
    if L is None and skipped is not None and pipe is not None:
        skipped.setdefault(name, []).append(pipe.name)
    return L


def _check_pipe(net: PipeNetwork, pipe: Pipe, surf: TinSurface | None, c, skipped: dict | None = None) -> list[Finding]:
    out: list[Finding] = []
    missing = []
    if pipe.start not in net.structures:
        missing.append(f"start structure '{pipe.start}'")
    if pipe.end not in net.structures:
        missing.append(f"end structure '{pipe.end}'")
    if not missing:
        if net.structures[pipe.start].invert_for(pipe.name) is None:
            missing.append(f"invert at {pipe.start}")
        if net.structures[pipe.end].invert_for(pipe.name) is None:
            missing.append(f"invert at {pipe.end}")
    if pipe.inside_diam_ft is None:
        missing.append("diameter")
    if missing:
        out.append(_finding("DATA_MISSING", net, "pipe", pipe.name, "Missing " + ", ".join(missing)))
    g = pipe_geometry(net, pipe)
    if g is None:
        return out

    slope_pct = g["slope"] * 100.0
    if g["inv_down"] > g["inv_up"] + 1e-6:
        out.append(_finding("SLOPE_ADVERSE", net, "pipe", pipe.name,
                            f"Invert rises from {g['inv_up']:.2f} at {pipe.start} to {g['inv_down']:.2f} at {pipe.end}",
                            value=slope_pct, limit=0.0, unit="%"))
    else:
        L = _limit(c, "min_slope_pct", pipe, skipped)
        if L and slope_pct < L.value - 1e-9:
            out.append(_finding("SLOPE_MIN", net, "pipe", pipe.name,
                                f"Slope {slope_pct:.3f}% is below {L.value:g}%",
                                value=slope_pct, limit=L.value, unit="%", criterion=L.citation))
        L = _limit(c, "max_slope_pct", pipe, skipped)
        if L and slope_pct > L.value + 1e-9:
            out.append(_finding("SLOPE_MAX", net, "pipe", pipe.name,
                                f"Slope {slope_pct:.2f}% is above {L.value:g}%",
                                value=slope_pct, limit=L.value, unit="%", criterion=L.citation))
        # Manning full-flow velocity with R = D/4 is only valid for circular pipe.
        if pipe.inside_diam_ft and g["slope"] > 0 and pipe.shape == "CircPipe":
            Lv = _limit(c, "min_full_flow_velocity_fps", pipe, skipped)
            Ln = _limit(c, "manning_n", pipe, skipped) if Lv else None
            if Lv and Ln:
                v = full_flow_velocity_fps(pipe.inside_diam_ft, g["slope"], Ln.value)
                if v < Lv.value - 1e-9:
                    out.append(_finding("VELOCITY_MIN", net, "pipe", pipe.name,
                                        f"Full-flow velocity {v:.2f} ft/s is below {Lv.value:g} ft/s (n = {Ln.value:g})",
                                        value=v, limit=Lv.value, unit="ft/s",
                                        criterion=Lv.citation if Ln.citation == Lv.citation
                                        else f"{Lv.citation}; n from {Ln.citation}"))

    if pipe.diam_in:
        L = _limit(c, "max_length_ft", pipe, skipped)
        if L and g["length"] > L.value + 1e-6:
            out.append(_finding("LENGTH_MAX", net, "pipe", pipe.name,
                                f"Length {g['length']:.1f} ft exceeds {L.value:.0f} ft for a {pipe.diam_in:.0f}-in pipe",
                                value=g["length"], limit=L.value, unit="ft", criterion=L.citation))

    if pipe.inside_diam_ft:
        L = _limit(c, "min_cover_ft", pipe, skipped)
        if L:
            out.extend(_check_cover(net, pipe, g, surf, L))
    return out


def _check_cover(net: PipeNetwork, pipe: Pipe, g: dict, surf: TinSurface | None, L) -> list[Finding]:
    up, down = g["up"], g["down"]
    plan = math.hypot(down.x - up.x, down.y - up.y)
    outside = pipe.inside_diam_ft + pipe.wall_ft
    # Ground and crown are both linear between TIN edge crossings, so these
    # points (plus the ends) contain the exact minimum cover. With no surface,
    # ground is interpolated between rims, which is linear, so the ends suffice.
    ts = surf.crossings(up.x, up.y, down.x, down.y) if surf is not None else [0.0, 1.0]
    worst = None  # (cover, t, x, y, ground)
    for t in ts:
        x, y = up.x + t * (down.x - up.x), up.y + t * (down.y - up.y)
        if surf is not None:
            ground = surf.elevation_at(x, y)
        elif up.rim is not None and down.rim is not None:
            ground = up.rim + t * (down.rim - up.rim)
        else:
            ground = None
        if ground is None:
            continue
        crown = g["inv_up"] + t * (g["inv_down"] - g["inv_up"]) + outside
        cover = ground - crown
        if worst is None or cover < worst[0]:
            worst = (cover, t, x, y, ground)
    if worst is None or worst[0] >= L.value - 1e-9:
        return []
    cover, t, x, y, ground = worst
    basis = f"surface '{surf.name}'" if surf is not None else "rims interpolated (no surface)"
    return [_finding("COVER_MIN", net, "pipe", pipe.name,
                     f"Minimum cover {cover:.2f} ft at {t * plan:.0f} ft from {pipe.start} "
                     f"(ground {ground:.2f}, from {basis}) is below {L.value:g} ft",
                     value=cover, limit=L.value, unit="ft", criterion=L.citation,
                     easting=x, northing=y, distance_along_ft=t * plan)]


def _check_structures(net: PipeNetwork, surf: TinSurface | None, c) -> list[Finding]:
    out: list[Finding] = []
    inv_tol = c.get("invert_tolerance_ft")
    rim_tol = c.get("rim_surface_tolerance_ft")
    for s in net.structures.values():
        ins = [i for i in s.inverts if i.flow_dir == "in" and i.pipe in net.pipes]
        outs = [i for i in s.inverts if i.flow_dir == "out" and i.pipe in net.pipes]
        if len(outs) > 1:
            out.append(_finding("MULTIPLE_OUTLETS", net, "structure", s.name,
                                f"{len(outs)} outlet pipes: {', '.join(o.pipe for o in outs)}",
                                easting=s.x, northing=s.y))
        if ins and outs:
            main_out = min(outs, key=lambda o: o.elev)
            low_in = min(ins, key=lambda i: i.elev)
            if main_out.elev > low_in.elev + inv_tol.value + 1e-6:
                out.append(_finding("INVERT_DROP", net, "structure", s.name,
                                    f"Outlet {main_out.pipe} invert {main_out.elev:.2f} is above inlet "
                                    f"{low_in.pipe} invert {low_in.elev:.2f}",
                                    value=main_out.elev - low_in.elev, limit=inv_tol.value, unit="ft", criterion=inv_tol.citation,
                                    easting=s.x, northing=s.y))
            out_d = net.pipes[main_out.pipe].diam_in
            big_in = max((net.pipes[i.pipe] for i in ins if net.pipes[i.pipe].diam_in),
                         key=lambda p: p.diam_in, default=None)
            if out_d and big_in and big_in.diam_in > out_d + 1e-6:
                out.append(_finding("SIZE_DECREASE", net, "structure", s.name,
                                    f"Inlet {big_in.name} ({big_in.diam_in:.0f} in) is larger than outlet "
                                    f"{main_out.pipe} ({out_d:.0f} in)",
                                    value=big_in.diam_in, limit=out_d, unit="in", easting=s.x, northing=s.y))
        if surf is not None and s.rim is not None:
            ground = surf.elevation_at(s.x, s.y)
            if ground is not None and abs(s.rim - ground) > rim_tol.value + 1e-9:
                out.append(_finding("RIM_SURFACE", net, "structure", s.name,
                                    f"Rim {s.rim:.2f} differs from surface {ground:.2f} by {s.rim - ground:+.2f} ft",
                                    value=s.rim - ground, limit=rim_tol.value, unit="ft", criterion=rim_tol.citation,
                                    easting=s.x, northing=s.y))
    return out


def load_criteria(path: str | Path | None):
    """Flat criteria YAML, a criteria profile YAML (has 'rules'), or None for the built-in examples."""
    if path is None:
        return Criteria()
    p = Path(path)
    if p.suffix.lower() in (".yaml", ".yml"):
        data = yaml.safe_load(p.read_text()) or {}
        if isinstance(data, dict) and "rules" in data:
            from .criteria_profile import profile_from_dict
            return profile_from_dict(data, str(p))
    return Criteria.load(p)


def run_checks(model: LandXMLModel, criteria=None, network: str | None = None,
               surface: str | None = None) -> dict:
    """Run every check. Returns {'summary': ..., 'findings': [Finding, ...]}."""
    c = criteria or Criteria()
    if network is not None and network not in model.networks:
        raise KeyError(f"No pipe network named '{network}'. Networks: {list(model.networks)}")
    if surface is not None and surface not in model.surfaces:
        raise KeyError(f"No surface named '{surface}'. Surfaces: {list(model.surfaces)}")
    surf = model.surfaces[surface] if surface else (next(iter(model.surfaces.values())) if len(model.surfaces) == 1 else None)
    nets = [model.networks[network]] if network else list(model.networks.values())

    findings: list[Finding] = []
    skipped: dict[str, list[str]] = {}
    for net in nets:
        for pipe in net.pipes.values():
            findings.extend(_check_pipe(net, pipe, surf, c, skipped))
        findings.extend(_check_structures(net, surf, c))

    order = {"error": 0, "warning": 1}
    findings.sort(key=lambda f: (order.get(f.severity, 2), f.network, f.check, f.element))
    summary = {
        "file": str(model.path),
        "networks_checked": [n.name for n in nets],
        "pipes_checked": sum(len(n.pipes) for n in nets),
        "structures_checked": sum(len(n.structures) for n in nets),
        "surface_used": surf.name if surf else None,
        "cover_basis": f"surface '{surf.name}'" if surf else "rim elevations interpolated (no single surface chosen)",
        "criteria_source": c.source,
        "not_checked": {k: sorted(set(v)) for k, v in skipped.items()},
        "errors": sum(f.severity == "error" for f in findings),
        "warnings": sum(f.severity == "warning" for f in findings),
    }
    return {"summary": summary, "findings": findings}
