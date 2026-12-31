"""Project criteria taken from the engineer's own documents.

A criteria profile is a list of rules. Each rule is one limit (minimum cover,
minimum slope, ...) with the value AS WRITTEN in the source, the conditions it
applies to (pipe material, diameter range), and a citation: which document,
where in it, and the exact words. The checker resolves, for every pipe, the
most specific rule that applies, and every finding quotes that rule.

Two ways to build a profile:
  1. A structured criteria table (Excel or CSV, see `TEMPLATE_HEADERS`): parsed
     directly, no AI involved. The citation is the table row itself, plus the
     engineer's own reference column (e.g. "FDOT Drainage Manual, 3.4").
  2. Any document (PDF, Word, Excel, web page): the agent reads it with
     read_document, drafts the rules, and `validate()` checks every rule against
     the source: the quote must be in the document at the stated place, and the
     value must appear in the quote. The engineer then approves the profile.

When a profile is in use, design limits that it doesn't cover are NOT filled
in from defaults: those checks are reported as "not checked".
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .documents import Document, find, norm

# limit -> (quantity kind, scope, plausible canonical range, conservative direction)
LIMITS: dict[str, dict] = {
    "min_cover_ft": {"kind": "length", "scope": "pipe", "range": (0.0, 20.0), "strict": "max",
                     "label": "Minimum cover over pipe"},
    "min_slope_pct": {"kind": "slope", "scope": "pipe", "range": (0.0, 20.0), "strict": "max",
                      "label": "Minimum pipe slope"},
    "max_slope_pct": {"kind": "slope", "scope": "pipe", "range": (0.1, 100.0), "strict": "min",
                      "label": "Maximum pipe slope"},
    "min_full_flow_velocity_fps": {"kind": "velocity", "scope": "pipe", "range": (0.5, 15.0), "strict": "max",
                                   "label": "Minimum full-flow velocity"},
    "manning_n": {"kind": "number", "scope": "pipe", "range": (0.008, 0.05), "strict": "max",
                  "label": "Manning's n"},
    "max_length_ft": {"kind": "length", "scope": "pipe", "range": (20.0, 3000.0), "strict": "min",
                      "label": "Maximum distance between structures"},
    "invert_tolerance_ft": {"kind": "length", "scope": "structure", "range": (0.0, 2.0), "strict": "min",
                            "label": "Outlet-above-inlet invert tolerance"},
    "rim_surface_tolerance_ft": {"kind": "length", "scope": "structure", "range": (0.0, 2.0), "strict": "min",
                                 "label": "Rim vs finished surface tolerance"},
}
# QA settings, not design criteria: a default is acceptable when no document sets them.
SETTINGS_DEFAULTS = {"invert_tolerance_ft": 0.0, "rim_surface_tolerance_ft": 0.10}

# words an engineer might use in a criteria table, mapped to limit codes
FRIENDLY = {
    "minimum cover": "min_cover_ft", "min cover": "min_cover_ft", "cover": "min_cover_ft",
    "minimum slope": "min_slope_pct", "min slope": "min_slope_pct",
    "maximum slope": "max_slope_pct", "max slope": "max_slope_pct",
    "minimum velocity": "min_full_flow_velocity_fps", "minimum full flow velocity": "min_full_flow_velocity_fps",
    "minimum full-flow velocity": "min_full_flow_velocity_fps", "min velocity": "min_full_flow_velocity_fps",
    "manning's n": "manning_n", "mannings n": "manning_n", "manning n": "manning_n", "roughness": "manning_n",
    "maximum pipe length": "max_length_ft", "maximum length": "max_length_ft", "max length": "max_length_ft",
    "maximum run length": "max_length_ft", "maximum distance between structures": "max_length_ft",
    "maximum spacing": "max_length_ft",
    "invert tolerance": "invert_tolerance_ft", "rim tolerance": "rim_surface_tolerance_ft",
}

_UNITS = {
    "length": {"ft": 1.0, "feet": 1.0, "foot": 1.0, "'": 1.0, "in": 1 / 12, "inch": 1 / 12, "inches": 1 / 12,
               '"': 1 / 12, "m": 3.280839895, "meter": 3.280839895, "meters": 3.280839895,
               "mm": 0.003280839895},
    "slope": {"%": 1.0, "percent": 1.0, "pct": 1.0, "ft/ft": 100.0, "m/m": 100.0},
    "velocity": {"fps": 1.0, "ft/s": 1.0, "ft/sec": 1.0, "feet per second": 1.0, "m/s": 3.280839895},
    "number": {"": 1.0, "-": 1.0, "none": 1.0, "n": 1.0},
}


class CriteriaError(ValueError):
    pass


def resolve_limit_name(text: str) -> str | None:
    t = norm(text).replace("_", " ")
    if text in LIMITS:
        return text
    if t in FRIENDLY:
        return FRIENDLY[t]
    for k, v in FRIENDLY.items():
        if t.startswith(k):
            return v
    return None


def to_canonical(limit: str, value: float, unit: str | None) -> float:
    kind = LIMITS[limit]["kind"]
    u = (unit or "").strip().lower()
    table = _UNITS[kind]
    if u not in table:
        raise CriteriaError(f"Unit '{unit}' doesn't fit {limit} (expected one of {sorted(k for k in table if k)})")
    return float(value) * table[u]


def _material_key(m: str | None) -> str:
    return re.sub(r"[\s\-_]", "", (m or "")).upper()


@dataclass
class Citation:
    document: str
    locator: str
    quote: str
    reference: str = ""  # e.g. "FDOT Drainage Manual (2026), Section 3.x", typed by the engineer

    def short(self) -> str:
        ref = f" [{self.reference}]" if self.reference else ""
        return f"{self.document}, {self.locator}{ref}"


@dataclass
class Rule:
    id: str
    limit: str
    value: float  # as written in the source
    unit: str  # as written in the source
    citation: Citation
    materials: list[str] = field(default_factory=list)
    min_diam_in: float | None = None
    max_diam_in: float | None = None
    canonical: float = 0.0

    def applies(self, material: str | None, diam_in: float | None) -> bool:
        if self.materials:
            if not material or _material_key(material) not in {_material_key(m) for m in self.materials}:
                return False
        if self.min_diam_in is not None or self.max_diam_in is not None:
            if diam_in is None:
                return False
            if self.min_diam_in is not None and diam_in < self.min_diam_in - 1e-6:
                return False
            if self.max_diam_in is not None and diam_in > self.max_diam_in + 1e-6:
                return False
        return True

    def specificity(self) -> tuple:
        width = (self.max_diam_in if self.max_diam_in is not None else 1e6) - \
                (self.min_diam_in if self.min_diam_in is not None else 0.0)
        return (1 if self.materials else 0, -width)

    def conditions(self) -> str:
        parts = []
        if self.materials:
            parts.append("/".join(self.materials))
        lo, hi = self.min_diam_in, self.max_diam_in
        if lo is not None and hi is not None:
            parts.append(f"{lo:g}-{hi:g} in")
        elif lo is not None:
            parts.append(f"{lo:g} in and larger")
        elif hi is not None:
            parts.append(f"up to {hi:g} in")
        return ", ".join(parts) or "all pipes"

    def to_yaml(self) -> dict:
        d = {"id": self.id, "limit": self.limit, "value": self.value, "unit": self.unit,
             "applies_to": {k: v for k, v in (("materials", self.materials), ("min_diam_in", self.min_diam_in),
                                               ("max_diam_in", self.max_diam_in)) if v not in (None, [])},
             "citation": {k: v for k, v in asdict(self.citation).items() if v}}
        if not d["applies_to"]:
            del d["applies_to"]
        return d


@dataclass
class Limit:
    value: float
    citation: str
    rule_id: str | None = None
    note: str = ""


@dataclass
class Profile:
    name: str
    rules: list[Rule]
    documents: list[dict] = field(default_factory=list)
    approved_by: str | None = None
    approved_at: str | None = None
    approval_method: str | None = None
    path: str | None = None

    @property
    def source(self) -> str:
        status = f"approved by {self.approved_by}" if self.approved_by else "DRAFT, not approved"
        docs = ", ".join(d.get("name", "?") for d in self.documents) or "no documents listed"
        return f"criteria profile '{self.name}' ({status}; from {docs})"

    def candidates(self, limit: str, material: str | None, diam_in: float | None) -> list[Rule]:
        return [r for r in self.rules if r.limit == limit and r.applies(material, diam_in)]

    def get(self, limit: str, pipe=None) -> Limit | None:
        scope = LIMITS[limit]["scope"]
        if scope == "pipe" and pipe is not None:
            cands = self.candidates(limit, pipe.material, pipe.diam_in)
        else:
            cands = [r for r in self.rules if r.limit == limit and not r.materials
                     and r.min_diam_in is None and r.max_diam_in is None]
        if not cands:
            if limit in SETTINGS_DEFAULTS:
                return Limit(SETTINGS_DEFAULTS[limit], "pipe-qa default (no criterion supplied for this QA tolerance)")
            return None
        best = max(r.specificity() for r in cands)
        top = [r for r in cands if r.specificity() == best]
        pick_max = LIMITS[limit]["strict"] == "max"
        chosen = (max if pick_max else min)(top, key=lambda r: r.canonical)
        note = ""
        if len({round(r.canonical, 6) for r in top}) > 1:
            note = (f"ambiguous: {', '.join(r.id for r in top)} all apply with different values; "
                    f"used the most conservative ({chosen.id})")
        return Limit(chosen.canonical, f"{chosen.id}: {chosen.citation.short()}", chosen.id, note)

    def to_yaml(self) -> str:
        data = {"name": self.name, "documents": self.documents}
        if self.approved_by:
            data.update({"approved_by": self.approved_by, "approved_at": self.approved_at,
                         "approval_method": self.approval_method})
        data["rules"] = [r.to_yaml() for r in self.rules]
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110)


# ------------------------------------------------------------------ parsing

def _num(v) -> float | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError as exc:
        raise CriteriaError(f"'{v}' is not a number") from exc


def profile_from_dict(data: dict, path: str | None = None) -> Profile:
    if not isinstance(data, dict) or "rules" not in data:
        raise CriteriaError("A criteria profile needs a 'rules' list")
    rules, seen = [], set()
    for i, r in enumerate(data["rules"] or [], 1):
        rid = str(r.get("id") or f"R{i}")
        if rid in seen:
            raise CriteriaError(f"Duplicate rule id {rid}")
        seen.add(rid)
        limit = resolve_limit_name(str(r.get("limit", "")))
        if limit is None:
            raise CriteriaError(f"{rid}: unknown limit '{r.get('limit')}'. Known: {sorted(LIMITS)}")
        value = _num(r.get("value"))
        if value is None:
            raise CriteriaError(f"{rid}: missing value")
        unit = str(r.get("unit") or "")
        canonical = to_canonical(limit, value, unit)
        cit = r.get("citation") or {}
        if not cit.get("document"):
            raise CriteriaError(f"{rid}: every rule needs a citation with the source document")
        app = r.get("applies_to") or {}
        mats = app.get("materials") or []
        if isinstance(mats, str):
            mats = [m.strip() for m in re.split(r"[,/;]", mats) if m.strip()]
        rules.append(Rule(rid, limit, value, unit,
                          Citation(str(cit.get("document")), str(cit.get("locator", "")), str(cit.get("quote", "")),
                                   str(cit.get("reference", ""))),
                          [str(m) for m in mats if str(m).strip() not in ("*", "all", "any")],
                          _num(app.get("min_diam_in")), _num(app.get("max_diam_in")), canonical))
    return Profile(str(data.get("name") or "unnamed criteria"), rules, list(data.get("documents") or []),
                   data.get("approved_by"), data.get("approved_at"), data.get("approval_method"), path)


def load_profile(path: str | Path) -> Profile:
    p = Path(path)
    return profile_from_dict(yaml.safe_load(p.read_text()) or {}, str(p))


TEMPLATE_HEADERS = {
    "id": ["rule id", "id", "rule"],
    "limit": ["limit", "criterion", "criteria", "parameter", "check"],
    "value": ["value", "limit value"],
    "unit": ["unit", "units"],
    "materials": ["materials", "material", "pipe material"],
    "min_diam_in": ["min diameter (in)", "min diameter", "min dia (in)", "min size (in)", "from diameter (in)"],
    "max_diam_in": ["max diameter (in)", "max diameter", "max dia (in)", "max size (in)", "to diameter (in)"],
    "reference": ["reference", "source", "section", "citation", "manual reference"],
    "quote": ["quote", "text", "requirement text"],
}


def profile_from_template(doc: Document, name: str | None = None) -> tuple[Profile, list[str]]:
    """Parse a structured criteria table (Excel/CSV rows split on ' | ')."""
    rows = [c for c in doc.chunks if c.kind == "table_row"]
    header_i, cols = None, {}
    for i, c in enumerate(rows):
        cells = [norm(x) for x in c.text.split(" | ")]
        found = {}
        for key, names in TEMPLATE_HEADERS.items():
            for j, cell in enumerate(cells):
                if cell in names:
                    found[key] = j
                    break
        if {"limit", "value", "unit"} <= set(found):
            header_i, cols = i, found
            break
    if header_i is None:
        raise CriteriaError(f"{doc.name}: no criteria table found. It needs a header row with at least "
                            f"Limit, Value and Unit columns (see the template).")
    rules, warnings = [], []
    for c in rows[header_i + 1:]:
        cells = c.text.split(" | ")
        get = lambda k: cells[cols[k]].strip() if k in cols and cols[k] < len(cells) else ""
        if not get("limit") and not get("value"):
            continue
        limit = resolve_limit_name(get("limit"))
        if limit is None:
            warnings.append(f"{c.locator}: unknown limit '{get('limit')}', row skipped")
            continue
        rid = get("id") or f"R{len(rules) + 1}"
        try:
            value = _num(get("value"))
            canonical = to_canonical(limit, value, get("unit"))
        except CriteriaError as exc:
            warnings.append(f"{c.locator}: {exc}; row skipped")
            continue
        mats = [m.strip() for m in re.split(r"[,/;]", get("materials")) if m.strip()
                and m.strip().lower() not in ("*", "all", "any")]
        rules.append(Rule(rid, limit, value, get("unit"),
                          Citation(doc.name, c.locator, c.text, get("reference")),
                          mats, _num(get("min_diam_in")), _num(get("max_diam_in")), canonical))
    prof = Profile(name or Path(doc.name).stem, rules, [{"name": doc.name, "sha256": doc.sha256}])
    return prof, warnings


# --------------------------------------------------------------- validation

def _numbers_in(text: str) -> list[float]:
    out = []
    for m in re.finditer(r"(?<![\w.])(\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)", text):
        try:
            out.append(float(m.group(1).replace(",", "")))
        except ValueError:
            pass
    return out


def _unit_after_value(quote: str, value: float, kind: str) -> str | None:
    """The unit written right after the value in the quote, if it is a unit of this kind."""
    units = sorted((u for u in _UNITS[kind] if u and u not in ("-", "n", "none")), key=len, reverse=True)
    for m in re.finditer(r"(?<![\w.])(\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)", quote):
        try:
            if abs(float(m.group(1).replace(",", "")) - value) > 1e-9:
                continue
        except ValueError:
            continue
        rest = quote[m.end():].lstrip().lower()
        for u in units:
            if rest.startswith(u) and (len(rest) == len(u) or not rest[len(u)].isalpha()):
                return u
    return None


def validate(profile: Profile, documents: list[Document]) -> dict:
    """Check every rule against its source. Returns {'ok': bool, 'rules': [...], 'problems': [...]}."""
    by_name = {d.name: d for d in documents}
    problems, report = [], []
    for r in profile.rules:
        status, notes = "grounded", []
        lo, hi = LIMITS[r.limit]["range"]
        if not (lo <= r.canonical <= hi):
            notes.append(f"value {r.canonical:g} (canonical) is outside the plausible range {lo}-{hi}; check the unit")
            status = "problem"
        doc = by_name.get(r.citation.document)
        if doc is None:
            notes.append(f"cited document '{r.citation.document}' was not supplied")
            status = "problem"
        elif not r.citation.quote.strip():
            notes.append("no quote given, so the rule can't be checked against the source")
            status = "problem"
        else:
            hits = find(doc, r.citation.quote, r.citation.locator or None)
            if not hits:
                anywhere = find(doc, r.citation.quote)
                if anywhere:
                    notes.append(f"quote found, but at '{anywhere[0].locator}', not '{r.citation.locator}'")
                else:
                    notes.append("quote not found in the document")
                status = "problem"
            if not any(abs(n - r.value) < 1e-9 for n in _numbers_in(r.citation.quote)):
                notes.append(f"the value {r.value:g} does not appear in the quote")
                status = "problem"
            else:
                written = _unit_after_value(r.citation.quote, r.value, LIMITS[r.limit]["kind"])
                if written is not None:
                    table = _UNITS[LIMITS[r.limit]["kind"]]
                    if abs(table[written] - table.get((r.unit or "").strip().lower(), float("nan"))) > 1e-12:
                        notes.append(f"the quote gives the value in '{written}' but the rule says '{r.unit}'")
                        status = "problem"
        report.append({"id": r.id, "limit": r.limit, "value": r.value, "unit": r.unit,
                       "canonical": round(r.canonical, 6), "applies_to": r.conditions(),
                       "citation": r.citation.short(), "status": status, "notes": notes})
        problems += [f"{r.id}: {n}" for n in notes]
    # conflicts: same limit, same conditions, different values
    for i, a in enumerate(profile.rules):
        for b in profile.rules[i + 1:]:
            if a.limit == b.limit and a.specificity() == b.specificity() and \
                    {_material_key(m) for m in a.materials} == {_material_key(m) for m in b.materials} and \
                    (a.min_diam_in, a.max_diam_in) == (b.min_diam_in, b.max_diam_in) and \
                    abs(a.canonical - b.canonical) > 1e-9:
                problems.append(f"{a.id} and {b.id}: same limit and conditions with different values")
    return {"ok": not problems, "rules": report, "problems": problems}


def coverage(profile: Profile, model, network: str | None = None) -> dict:
    """Which pipes get which rule, and which pipes have no applicable rule for a design limit."""
    nets = [model.networks[network]] if network else list(model.networks.values())
    rows, gaps, ambiguous = [], [], []
    for net in nets:
        for p in net.pipes.values():
            row = {"network": net.name, "pipe": p.name, "material": p.material,
                   "diameter_in": None if p.diam_in is None else round(p.diam_in, 1)}
            for lim, meta in LIMITS.items():
                if meta["scope"] != "pipe":
                    continue
                L = profile.get(lim, p)
                row[lim] = None if L is None else (L.rule_id or "default")
                if L is None:
                    gaps.append(f"{p.name} ({p.material or 'material unknown'}, "
                                f"{'?' if p.diam_in is None else f'{p.diam_in:g}'} in): no rule for {lim}")
                elif L.note:
                    ambiguous.append(f"{p.name} {lim}: {L.note}")
            rows.append(row)
    return {"pipes": rows, "gaps": gaps, "ambiguous": ambiguous}


def approve(profile: Profile, approved_by: str, method: str) -> Profile:
    profile.approved_by = approved_by
    profile.approved_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    profile.approval_method = method
    return profile
