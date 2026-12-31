"""Read pipe networks and TIN surfaces from a LandXML 1.x file.

All lengths and elevations are converted to US feet on load, so the
criteria file is always in feet, inches and ft/s regardless of the source
units. LandXML stores coordinates as "northing easting [elevation]".
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .surface import TinSurface

# Conversion of LandXML unit names to feet.
_LINEAR_TO_FT = {
    # US survey and international feet are both treated as 1.0 so reported
    # coordinates match the drawing; the 2-ppm difference does not affect checks.
    "usSurveyFoot": 1.0,
    "foot": 1.0,
    "feet": 1.0,
    "internationalFoot": 1.0,
    "meter": 3.280839895,
    "millimeter": 0.003280839895,
    "centimeter": 0.03280839895,
    "kilometer": 3280.839895,
}
_DIAM_TO_FT = {
    "inch": 1.0 / 12.0,
    "foot": 1.0,
    "feet": 1.0,
    "usSurveyFoot": 1.0,
    "internationalFoot": 1.0,
    "millimeter": 0.003280839895,
    "centimeter": 0.03280839895,
    "meter": 3.280839895,
}


class LandXMLError(ValueError):
    """The file is not LandXML, or a required part is missing."""


def _local(tag: str) -> str:
    """Strip the XML namespace so LandXML 1.0, 1.1 and 1.2 all read the same."""
    return tag.rsplit("}", 1)[-1]


def _children(el: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in el if _local(c.tag) == name]


def _child(el: ET.Element, name: str) -> ET.Element | None:
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _unit_factor(table: dict[str, float], name: str | None, default: float) -> float:
    if not name:
        return default
    for key, val in table.items():
        if key.lower() == name.lower():
            return val
    raise LandXMLError(f"Unsupported unit '{name}'")


def _float(el: ET.Element, attr: str) -> float | None:
    v = el.get(attr)
    if v is None or v.strip() == "":
        return None
    try:
        return float(v)
    except ValueError as exc:
        raise LandXMLError(f"Attribute {attr}='{v}' on <{_local(el.tag)}> is not a number") from exc


def _ne(text: str | None) -> tuple[float, float]:
    """LandXML point text 'N E [Z]' -> (easting, northing)."""
    parts = (text or "").split()
    if len(parts) < 2:
        raise LandXMLError(f"Bad coordinate text '{text}'")
    n, e = float(parts[0]), float(parts[1])
    return e, n


@dataclass
class Invert:
    pipe: str
    elev: float
    flow_dir: str  # "in" or "out"


@dataclass
class Structure:
    name: str
    x: float
    y: float
    rim: float | None
    sump: float | None
    inverts: list[Invert] = field(default_factory=list)
    desc: str = ""
    shape: str = "unknown"  # CircStruct, RectStruct, InletStruct, OutletStruct, Connection
    size_in: str = ""  # "48" for circular, "48x36" for rectangular, as inches

    @property
    def type_label(self) -> str:
        """What the structure is, for quantities: its description if the export has one, else shape and size."""
        if self.desc:
            return self.desc
        names = {"CircStruct": "circular structure", "RectStruct": "rectangular structure",
                 "InletStruct": "inlet/endwall", "OutletStruct": "outlet/endwall", "Connection": "connection"}
        base = names.get(self.shape, self.shape)
        return f"{base} {self.size_in} in".strip() if self.size_in else base

    def invert_for(self, pipe: str) -> Invert | None:
        for inv in self.inverts:
            if inv.pipe == pipe:
                return inv
        return None


@dataclass
class Pipe:
    name: str
    start: str
    end: str
    inside_diam_ft: float | None
    wall_ft: float
    length_attr_ft: float | None
    shape: str
    desc: str = ""
    material: str | None = None

    @property
    def diam_in(self) -> float | None:
        return None if self.inside_diam_ft is None else self.inside_diam_ft * 12.0


@dataclass
class PipeNetwork:
    name: str
    net_type: str
    structures: dict[str, Structure]
    pipes: dict[str, Pipe]

    def plan_length_ft(self, pipe: Pipe) -> float:
        a, b = self.structures[pipe.start], self.structures[pipe.end]
        return math.hypot(b.x - a.x, b.y - a.y)


@dataclass
class LandXMLModel:
    path: Path
    linear_unit: str
    diameter_unit: str
    networks: dict[str, PipeNetwork]
    surfaces: dict[str, TinSurface]
    linear_factor: float = 1.0    # file units -> feet
    diameter_factor: float = 1.0 / 12.0  # file diameter units -> feet

    def summary(self) -> dict:
        return {
            "file": str(self.path),
            "source_units": {"linear": self.linear_unit, "diameter": self.diameter_unit},
            "reported_units": "feet (elevations, lengths), inches (diameters)",
            "networks": [
                {"name": n.name, "type": n.net_type, "structures": len(n.structures), "pipes": len(n.pipes)}
                for n in self.networks.values()
            ],
            "surfaces": [{"name": s.name, "points": s.point_count, "triangles": s.triangle_count}
                         for s in self.surfaces.values()],
        }


def _read_units(root: ET.Element) -> tuple[str, str, float, float]:
    units = _child(root, "Units")
    sys_el = None
    if units is not None:
        # An Element with no children is falsy, so test for None explicitly.
        sys_el = _child(units, "Imperial")
        if sys_el is None:
            sys_el = _child(units, "Metric")
    if sys_el is None:
        # No Units element: assume feet and inches, the Civil 3D imperial default.
        return "foot (assumed)", "inch (assumed)", 1.0, 1.0 / 12.0
    is_metric = _local(sys_el.tag) == "Metric"
    lin = sys_el.get("linearUnit") or ("meter" if is_metric else "foot")
    dia = sys_el.get("diameterUnit") or ("millimeter" if is_metric else "inch")
    return lin, dia, _unit_factor(_LINEAR_TO_FT, lin, 1.0), _unit_factor(_DIAM_TO_FT, dia, 1.0 / 12.0)


def _read_surface(el: ET.Element, lf: float) -> TinSurface | None:
    definition = _child(el, "Definition")
    if definition is None:
        return None
    pnts, faces = _child(definition, "Pnts"), _child(definition, "Faces")
    if pnts is None or faces is None:
        return None
    pts: dict[str, tuple[float, float, float]] = {}
    for p in _children(pnts, "P"):
        parts = (p.text or "").split()
        if len(parts) < 3:
            continue
        n, e, z = (float(v) for v in parts[:3])
        pts[p.get("id", str(len(pts) + 1))] = (e * lf, n * lf, z * lf)
    tris = []
    for f in _children(faces, "F"):
        if f.get("i") == "1":  # invisible face (outside the boundary)
            continue
        ids = (f.text or "").split()
        if len(ids) >= 3 and all(i in pts for i in ids[:3]):
            tris.append(tuple(pts[i] for i in ids[:3]))
    if not tris:
        return None
    return TinSurface(el.get("name", "surface"), tris, len(pts))


def _read_network(el: ET.Element, lf: float, df: float) -> PipeNetwork:
    name = el.get("name", "network")
    structs: dict[str, Structure] = {}
    pipes: dict[str, Pipe] = {}
    structs_el = _child(el, "Structs")
    for s in _children(structs_el, "Struct") if structs_el is not None else []:
        center = _child(s, "Center")
        if center is None:
            raise LandXMLError(f"Structure '{s.get('name')}' in '{name}' has no <Center>")
        x, y = _ne(center.text)
        rim, sump = _float(s, "elevRim"), _float(s, "elevSump")
        st = Structure(
            name=s.get("name", f"S{len(structs) + 1}"),
            x=x * lf, y=y * lf,
            rim=None if rim is None else rim * lf,
            sump=None if sump is None else sump * lf,
            desc=s.get("desc", ""),
        )
        for tag in ("CircStruct", "RectStruct", "InletStruct", "OutletStruct", "Connection"):
            sec = _child(s, tag)
            if sec is not None:
                st.shape = tag
                if tag == "CircStruct" and _float(sec, "diameter") is not None:
                    st.size_in = f"{_float(sec, 'diameter') * df * 12:g}"
                elif tag == "RectStruct" and _float(sec, "length") is not None and _float(sec, "width") is not None:
                    st.size_in = f"{_float(sec, 'length') * df * 12:g}x{_float(sec, 'width') * df * 12:g}"
                break
        for inv in _children(s, "Invert"):
            elev = _float(inv, "elev")
            if elev is None or not inv.get("refPipe"):
                continue
            st.inverts.append(Invert(inv.get("refPipe"), elev * lf, (inv.get("flowDir") or "").lower()))
        structs[st.name] = st

    pipes_el = _child(el, "Pipes")
    for p in _children(pipes_el, "Pipe") if pipes_el is not None else []:
        diam, wall, shape, material = None, 0.0, "unknown", p.get("material")
        for tag, dim in (("CircPipe", "diameter"), ("ElliPipe", "height"), ("EggPipe", "height"), ("RectPipe", "height")):
            sec = _child(p, tag)
            if sec is not None:
                shape = tag
                material = sec.get("material") or material
                d = _float(sec, dim)
                diam = None if d is None else d * df
                t = _float(sec, "thickness")
                wall = 0.0 if t is None else t * df
                break
        length = _float(p, "length")
        pipe = Pipe(
            name=p.get("name", f"P{len(pipes) + 1}"),
            start=p.get("refStart", ""), end=p.get("refEnd", ""),
            inside_diam_ft=diam, wall_ft=wall,
            length_attr_ft=None if length is None else length * lf,
            shape=shape, desc=p.get("desc", ""),
            material=(material or "").strip() or None,
        )
        pipes[pipe.name] = pipe
    return PipeNetwork(name, el.get("pipeNetType", ""), structs, pipes)


def load(path: str | Path) -> LandXMLModel:
    path = Path(path)
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise LandXMLError(f"{path.name} is not valid XML: {exc}") from exc
    if _local(root.tag) != "LandXML":
        raise LandXMLError(f"{path.name} is not a LandXML file (root is <{_local(root.tag)}>)")
    lin, dia, lf, df = _read_units(root)

    networks: dict[str, PipeNetwork] = {}
    for pn_group in _children(root, "PipeNetworks"):
        for pn in _children(pn_group, "PipeNetwork"):
            net = _read_network(pn, lf, df)
            networks[net.name] = net

    surfaces: dict[str, TinSurface] = {}
    for s_group in _children(root, "Surfaces"):
        for s in _children(s_group, "Surface"):
            surf = _read_surface(s, lf)
            if surf is not None:
                surfaces[surf.name] = surf
    return LandXMLModel(path, lin, dia, networks, surfaces, lf, df)
