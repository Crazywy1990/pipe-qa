"""A pay-item library: item numbers the engineer supplied when the pay-item source didn't have one.

When the agent can't find a pay item for a quantity in the engineer's pay-item
source, it asks the engineer. With the engineer's approval the answer is saved
here, so next time the agent can propose it without asking again.

Rules:
  * Entries are scoped to a catalog (for example "FDOT"): an FDOT item is never
    reused for another agency's bid.
  * Saving needs the engineer's approval; each entry records who supplied it,
    when, how it was approved, and a note (for example "per FDOT district
    estimator, RFI 12").
  * The file is append-only. Saving a new item for the same quantity marks the
    old entry as superseded instead of deleting it.
  * Reuse is visible. An item proposed from the library is cited as
    "engineer-provided" unless the item number is found in a pay-item source
    supplied this time, in which case it is cited to that source instead.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .documents import Document, norm
from .qto import PIPE_UNITS, STRUCT_UNITS, PayItem, QtyGroup

ANY = {"any", "*", "all", ""}


@dataclass
class LibraryEntry:
    id: str
    catalog: str
    item: str
    description: str
    unit: str
    match: dict
    provided_by: str
    provided_at: str
    approval_method: str
    note: str = ""
    superseded_by: str | None = None

    def as_pay_item(self) -> PayItem:
        return PayItem(self.item, self.description, self.unit, clean_match(self.match),
                       {"type": "engineer", "provided_by": self.provided_by, "provided_at": self.provided_at,
                        "library_entry": self.id, "catalog": self.catalog, "note": self.note})

    def specificity(self) -> int:
        m = clean_match(self.match)
        return sum(1 for k in ("shape", "diam_in", "materials", "struct_type") if m.get(k))


def clean_match(match: dict) -> dict:
    """Drop 'any'-style values so they don't restrict matching."""
    m = {k: v for k, v in (match or {}).items() if v not in (None, "", [])}
    mats = m.get("materials")
    if mats is not None:
        mats = [mats] if isinstance(mats, str) else list(mats)
        mats = [x for x in mats if str(x).strip().lower() not in ANY]
        if mats:
            m["materials"] = mats
        else:
            m.pop("materials")
    return m


def _key(catalog: str, match: dict) -> tuple:
    m = clean_match(match)
    mats = tuple(sorted(str(x).upper() for x in m.get("materials", [])))
    return (catalog.strip().upper(), m.get("kind"), m.get("shape"),
            None if m.get("diam_in") is None else float(m["diam_in"]), mats, norm(str(m.get("struct_type") or "")))


@dataclass
class Library:
    path: Path
    entries: list[LibraryEntry] = field(default_factory=list)

    def active(self, catalog: str) -> list[LibraryEntry]:
        c = catalog.strip().upper()
        return [e for e in self.entries if e.catalog.strip().upper() == c and not e.superseded_by]

    def lookup(self, group: QtyGroup, catalog: str) -> LibraryEntry | None:
        hits = [e for e in self.active(catalog) if e.as_pay_item().matches(group)]
        if not hits:
            return None
        return max(hits, key=lambda e: (e.specificity(), e.provided_at))


def default_path() -> Path:
    env = os.environ.get("PIPEQA_PAY_LIBRARY")
    if env:
        return Path(env).expanduser().resolve()
    root = os.environ.get("PIPEQA_ROOT")
    return (Path(root).expanduser().resolve() if root else Path.cwd()) / "pay_item_library.yaml"


def load(path: str | Path | None = None) -> Library:
    p = Path(path).expanduser().resolve() if path else default_path()
    if not p.exists():
        return Library(p, [])
    data = yaml.safe_load(p.read_text()) or {}
    defaults = {"description": "", "note": "", "approval_method": "", "provided_at": "", "superseded_by": None,
                "match": {}}
    entries = []
    for e in data.get("entries", []):
        vals = {k: e.get(k, defaults.get(k)) for k in LibraryEntry.__dataclass_fields__}
        missing = [k for k in ("id", "catalog", "item", "unit", "provided_by") if not vals.get(k)]
        if missing:
            raise ValueError(f"{p.name}: a library entry is missing {missing}")
        entries.append(LibraryEntry(**vals))
    return Library(p, entries)


def _save(lib: Library) -> None:
    data = {"about": "pipe-qa pay-item library: engineer-provided pay items, reused in later bids. Append-only.",
            "entries": [{k: v for k, v in e.__dict__.items() if v is not None} for e in lib.entries]}
    lib.path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=lib.path.parent, prefix=".paylib-", suffix=".yaml")
    with os.fdopen(fd, "w") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True, width=110)
    os.replace(tmp, lib.path)  # atomic: a crash never leaves a half-written library


def validate_entry(item: str, unit: str, match: dict, catalog: str) -> list[str]:
    problems = []
    if not str(item).strip():
        problems.append("item number is empty")
    if not catalog.strip():
        problems.append("catalog is required (for example 'FDOT')")
    m = clean_match(match)
    kind = m.get("kind")
    if kind not in ("pipe", "structure"):
        problems.append("match.kind must be 'pipe' or 'structure'")
    u = unit.upper()
    if kind == "pipe":
        if u not in PIPE_UNITS:
            problems.append(f"unit {unit} doesn't fit pipe length (use LF)")
        if m.get("diam_in") is None:
            problems.append("a pipe item needs match.diam_in")
    if kind == "structure":
        if u not in STRUCT_UNITS:
            problems.append(f"unit {unit} doesn't fit a structure count (use EA)")
        if not m.get("struct_type"):
            problems.append("a structure item needs match.struct_type")
    return problems


def remember(lib: Library, catalog: str, item: str, description: str, unit: str, match: dict,
             provided_by: str, approval_method: str, note: str = "") -> LibraryEntry:
    problems = validate_entry(item, unit, match, catalog)
    if not provided_by.strip():
        problems.append("provided_by is required")
    if problems:
        raise ValueError("Not saved: " + "; ".join(problems))
    key = _key(catalog, match)
    new = LibraryEntry(f"L{len(lib.entries) + 1}", catalog.strip(), str(item).strip(), description.strip(),
                       unit.upper(), clean_match(match), provided_by.strip(),
                       datetime.now(timezone.utc).isoformat(timespec="seconds"), approval_method, note.strip())
    for e in lib.active(catalog):
        if _key(e.catalog, e.match) == key:
            if e.item == new.item and e.unit == new.unit:
                return e  # already known; nothing to change
            e.superseded_by = new.id
    lib.entries.append(new)
    _save(lib)
    return new


def find_in_sources(item: str, documents: list[Document]) -> dict | None:
    """A source citation if the item number appears in one of the supplied pay-item sources."""
    target = norm(item)
    for d in documents:
        for c in d.chunks:
            if target and target in norm(c.text):
                return {"document": d.name, "locator": c.locator, "quote": c.text}
    return None


def suggest(groups: list[QtyGroup], lib: Library, catalog: str, documents: list[Document] | None = None,
            already_mapped: list[PayItem] | None = None) -> dict:
    """Pay items from the library for quantities the current map doesn't cover."""
    mapped = already_mapped or []
    suggestions, still_unmapped = [], []
    taken: set[str] = set()
    for g in groups:
        if any(it.matches(g) for it in mapped):
            continue
        e = lib.lookup(g, catalog)
        if e is None:
            still_unmapped.append(g.to_dict())
            continue
        if e.id in taken:
            continue
        taken.add(e.id)
        cit = find_in_sources(e.item, documents or [])
        suggestions.append({
            "item": e.item, "description": e.description, "unit": e.unit, "match": clean_match(e.match),
            "citation": cit or e.as_pay_item().citation,
            "basis": "found in this pay-item source" if cit else
                     f"engineer-provided ({e.provided_by}, {e.provided_at[:10]}, library {e.id})",
            "for_quantities": [x.key for x in groups if e.as_pay_item().matches(x)],
        })
    return {"catalog": catalog, "library": str(lib.path), "suggestions": suggestions, "still_unmapped": still_unmapped}
