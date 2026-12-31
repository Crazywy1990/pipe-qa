"""Build a small synthetic LandXML storm network with known, deliberate defects.

Nothing here comes from a real project. The surface falls 0.4% to the east
and 0.2% to the south, with a north-south swale at E = 200 that cuts the
cover over P-1. Planted defects (with the default criteria):

  P-1  COVER_MIN      swale leaves ~1.0 ft of cover mid-run
  P-2  SLOPE_MIN      0.05% slope
  P-2  VELOCITY_MIN   ~1.7 ft/s full-flow
  P-3  LENGTH_MAX     450 ft run of 24-in pipe
  P-5  SLOPE_ADVERSE  invert rises toward S-5
  S-2  SIZE_DECREASE  30-in inlet P-4 into 24-in outlet P-2
  S-3  INVERT_DROP    outlet P-3 invert 0.2 ft above inlet P-2
  S-4  RIM_SURFACE    rim set 0.5 ft above the surface
"""
from __future__ import annotations

import math
import sys
from pathlib import Path


def ground(e: float, n: float) -> float:
    swale = 3.0 * math.exp(-((e - 200.0) ** 2) / (2 * 12.0 ** 2))
    return 20.0 - 0.004 * e + 0.002 * (n - 200.0) - swale


STRUCTS = {  # name: (easting, northing, rim offset from ground)
    "S-1": (100, 200, 0.0), "S-2": (300, 200, 0.0), "S-3": (500, 200, 0.0),
    "S-4": (950, 200, 0.5), "S-5": (300, 400, 0.0), "S-6": (300, 600, 0.0),
}
# name: (from, to, diameter in, wall in, invert up, invert down[, material])  material defaults to RCP
PIPES = {
    "P-1": ("S-1", "S-2", 18, 2.5, 14.00, 13.00),
    "P-2": ("S-2", "S-3", 24, 3.0, 12.80, 12.70),
    "P-3": ("S-3", "S-4", 24, 3.0, 12.90, 10.60),
    "P-4": ("S-5", "S-2", 30, 3.5, 14.00, 12.90),
    "P-5": ("S-6", "S-5", 18, 2.5, 14.50, 14.80, "HDPE"),
}


def build(structs: dict | None = None, pipes: dict | None = None, ground_fn=None,
          metric: bool = False) -> str:
    structs = STRUCTS if structs is None else structs
    pipes = PIPES if pipes is None else pipes
    ground_fn = ground if ground_fn is None else ground_fn
    k = 0.3048 if metric else 1.0  # write coordinates in meters, diameters in mm
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" version="1.2" '
           'date="2026-12-29" time="00:00:00">',
           ('  <Units><Metric linearUnit="meter" diameterUnit="millimeter" areaUnit="squareMeter" '
            'volumeUnit="cubicMeter"/></Units>') if metric else
           ('  <Units><Imperial areaUnit="squareFoot" linearUnit="USSurveyFoot" volumeUnit="cubicYard" '
            'temperatureUnit="fahrenheit" pressureUnit="inchHG" diameterUnit="inch" angularUnit="decimal degrees" '
            'directionUnit="decimal degrees"/></Units>'),
           '  <Application name="pipe-qa sample generator" version="0.1"/>']

    # TIN on a 10-ft grid
    step, e0, e1, n0, n1 = 10, 0, 1000, 100, 700
    cols, rows = (e1 - e0) // step + 1, (n1 - n0) // step + 1
    out.append('  <Surfaces><Surface name="FG"><Definition surfType="TIN"><Pnts>')
    pid = lambda i, j: j * cols + i + 1
    for j in range(rows):
        for i in range(cols):
            e, n = e0 + i * step, n0 + j * step
            out.append(f'    <P id="{pid(i, j)}">{n * k:.4f} {e * k:.4f} {ground_fn(e, n) * k:.4f}</P>')
    out.append('  </Pnts><Faces>')
    for j in range(rows - 1):
        for i in range(cols - 1):
            a, b, c, d = pid(i, j), pid(i + 1, j), pid(i + 1, j + 1), pid(i, j + 1)
            out.append(f'    <F>{a} {b} {c}</F>')
            out.append(f'    <F>{a} {c} {d}</F>')
    out.append('  </Faces></Definition></Surface></Surfaces>')

    out.append('  <PipeNetworks><PipeNetwork name="Storm" pipeNetType="storm"><Structs>')
    for name, (e, n, off) in structs.items():
        rim = ground_fn(e, n) + off
        invs = []
        for pname, (a, b, _d, _w, iu, idn, *_m) in pipes.items():
            if a == name:
                invs.append(f'<Invert elev="{iu * k:.4f}" flowDir="out" refPipe="{pname}"/>')
            if b == name:
                invs.append(f'<Invert elev="{idn * k:.4f}" flowDir="in" refPipe="{pname}"/>')
        sump = (min(float(x.split('"')[1]) for x in invs) - 0.5 * k) if invs else rim * k - 5 * k
        out.append(f'    <Struct name="{name}" elevRim="{rim * k:.4f}" elevSump="{sump:.4f}">'
                   f'<Center>{n * k:.4f} {e * k:.4f}</Center><CircStruct diameter="48"/>{"".join(invs)}</Struct>')
    out.append('  </Structs><Pipes>')
    for pname, (a, b, d, w, iu, idn, *mat) in pipes.items():
        material = mat[0] if mat else "RCP"
        ea, na, _ = structs[a]
        eb, nb, _ = structs[b]
        length = math.hypot(eb - ea, nb - na)
        dk = 25.4 if metric else 1.0
        out.append(f'    <Pipe name="{pname}" refStart="{a}" refEnd="{b}" length="{length * k:.4f}">'
                   f'<CircPipe diameter="{d * dk:.2f}" thickness="{w * dk:.2f}" material="{material}"/></Pipe>')
    out.append('  </Pipes></PipeNetwork></PipeNetworks>')
    out.append('</LandXML>')
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    dest = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name("sample_storm.xml"))
    dest.write_text(build())
    print(f"wrote {dest}")
