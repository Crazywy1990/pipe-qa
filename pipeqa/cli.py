"""Command line: pipeqa check model.xml [--criteria criteria.yaml] [--out report.xlsx]"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import landxml
from .checks import Criteria, load_criteria, run_checks
from .report import console_table, to_json, write_csv, write_xlsx


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pipeqa", description="QA checks for storm pipe networks in LandXML.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    info = sub.add_parser("info", help="List the pipe networks and surfaces in a LandXML file")
    info.add_argument("file")

    chk = sub.add_parser("check", help="Run the QA checks")
    chk.add_argument("file")
    chk.add_argument("--criteria", help="YAML criteria file (default: built-in example values)")
    chk.add_argument("--network", help="Only this pipe network")
    chk.add_argument("--surface", help="Finished-grade surface for cover and rim checks")
    chk.add_argument("--out", help="Write findings to .xlsx, .csv or .json")
    chk.add_argument("--json", action="store_true", help="Print JSON instead of a table")

    pro = sub.add_parser("propose", help="Propose fixes for the findings (writes nothing)")
    pro.add_argument("file")
    pro.add_argument("--criteria")
    pro.add_argument("--network")
    pro.add_argument("--surface")
    pro.add_argument("--json", action="store_true")

    fx = sub.add_parser("fix", help="Apply approved proposals to a NEW file, with a change log")
    fx.add_argument("file")
    fx.add_argument("--apply", required=True, help="Comma-separated proposal IDs, e.g. FIX-1,FIX-7")
    fx.add_argument("--out", required=True, help="New LandXML file to write (must not exist)")
    fx.add_argument("--approved-by", required=True, help="Engineer approving the changes")
    fx.add_argument("--note", default="")
    fx.add_argument("--criteria")
    fx.add_argument("--network")
    fx.add_argument("--surface")

    rd = sub.add_parser("read", help="Show a document (path or link) as citable chunks with locators")
    rd.add_argument("source")

    cr = sub.add_parser("criteria", help="Build, validate and approve project criteria from documents")
    csub = cr.add_subparsers(dest="ccmd", required=True)
    ct = csub.add_parser("table", help="Draft a profile from a criteria table (Excel/CSV)")
    ct.add_argument("source")
    ct.add_argument("--out", required=True, help="Draft profile .yaml to write (must not exist)")
    cv = csub.add_parser("validate", help="Check a profile against its source documents")
    cv.add_argument("profile")
    cv.add_argument("--source", action="append", required=True, help="Source document (repeat for several)")
    cc = csub.add_parser("coverage", help="Which pipes have no applicable rule")
    cc.add_argument("profile")
    cc.add_argument("model")
    ca = csub.add_parser("approve", help="Validate and save as the approved project criteria")
    ca.add_argument("profile")
    ca.add_argument("--source", action="append", required=True)
    ca.add_argument("--out", required=True)
    ca.add_argument("--approved-by", required=True)

    qt = sub.add_parser("qto", help="Drainage quantities: pipe LF by size/material, structures by type")
    qt.add_argument("file")
    qt.add_argument("--network")
    bd = sub.add_parser("bid", help="Bid-item table from a pay-item map and its source")
    bd.add_argument("file")
    bd.add_argument("--map", required=True)
    bd.add_argument("--source", action="append", required=True, help="Pay-item source document or link")
    bd.add_argument("--out", help="Write the table to a new .xlsx")
    bd.add_argument("--network")
    df = sub.add_parser("diff", help="Compare two submittals and explain quantity changes")
    df.add_argument("before")
    df.add_argument("after")
    df.add_argument("--map")
    df.add_argument("--source", action="append", default=[])
    df.add_argument("--criteria")
    df.add_argument("--network")
    df.add_argument("--json", action="store_true")

    vf = sub.add_parser("verify", help="Check a CAD re-export against an approved change log")
    vf.add_argument("change_log", help="<fixed>.xml.changes.json written by 'pipeqa fix'")
    vf.add_argument("export", help="New LandXML exported from CAD after making the changes")
    vf.add_argument("--before", help="Original export (default: the source named in the change log)")
    vf.add_argument("--criteria")
    vf.add_argument("--tolerance", type=float, default=0.005, help="Elevation tolerance, ft (default 0.005)")
    vf.add_argument("--out", help="Write the verification record to a new .json")
    vf.add_argument("--json", action="store_true")

    pl = sub.add_parser("payitem", help="Pay-item library: items the engineer supplied, reused later")
    psub = pl.add_subparsers(dest="pcmd", required=True)
    pr = psub.add_parser("remember", help="Save an engineer-provided pay item")
    pr.add_argument("--catalog", required=True, help="Agency list, e.g. FDOT")
    pr.add_argument("--item", required=True)
    pr.add_argument("--description", default="")
    pr.add_argument("--unit", required=True)
    pr.add_argument("--kind", required=True, choices=["pipe", "structure"])
    pr.add_argument("--diam", type=float, help="Pipe diameter, inches")
    pr.add_argument("--shape", help="CircPipe, ElliPipe, RectPipe ...")
    pr.add_argument("--materials", default="any", help="Comma-separated, or 'any'")
    pr.add_argument("--struct-type", help="Structure type as shown by 'pipeqa qto'")
    pr.add_argument("--by", required=True, help="Engineer who supplied it")
    pr.add_argument("--note", default="")
    pr.add_argument("--library", help="Library file (default: pay_item_library.yaml)")
    ps = psub.add_parser("suggest", help="Library items for quantities a map doesn't cover")
    ps.add_argument("file")
    ps.add_argument("--catalog", required=True)
    ps.add_argument("--map")
    ps.add_argument("--source", action="append", default=[])
    ps.add_argument("--library")
    pls = psub.add_parser("list", help="Show the library")
    pls.add_argument("--catalog")
    pls.add_argument("--library")
    args = ap.parse_args(argv)

    if args.cmd in ("read", "criteria", "qto", "bid", "diff", "payitem", "verify"):
        try:
            return _more(args)
        except (KeyError, ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    try:
        model = landxml.load(args.file)
    except (OSError, landxml.LandXMLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.cmd == "info":
        import json
        print(json.dumps(model.summary(), indent=2))
        return 0

    if args.cmd == "propose":
        import json
        from .fixes import propose_fixes
        try:
            plan = propose_fixes(model, load_criteria(args.criteria), args.network, args.surface)
        except (KeyError, ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps({"qa_summary": plan["qa_summary"], "proposals": [p.to_dict() for p in plan["proposals"]]}, indent=2))
            return 0
        for p in plan["proposals"]:
            also = f" (+ {', '.join(p.also_for)})" if p.also_for else ""
            print(f"{p.id}  [{p.judgment}]  {p.finding['check']} {p.finding['element']}{also}")
            print(f"    {p.summary}")
            for ch in p.changes:
                print(f"      change: {ch.describe()}")
            if p.changes:
                print(f"      what-if: errors {p.errors_before} -> {p.errors_after}, warnings {p.warnings_before} -> "
                      f"{p.warnings_after}; resolves {', '.join(p.resolves) or 'none'}; "
                      f"introduces {', '.join(p.introduces) or 'none'}")
            else:
                print("      no automatic change")
            for n in p.notes:
                print(f"      note: {n}")
            print()
        return 0

    if args.cmd == "fix":
        from .fixes import apply_fixes
        try:
            log = apply_fixes(model, [i.strip() for i in args.apply.split(",") if i.strip()], args.out,
                              args.approved_by, load_criteria(args.criteria), args.network, args.surface, args.note)
        except (KeyError, ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"Wrote {log['output_file']} ({len(log['changes'])} changes), approved by {log['approved_by']}.")
        for ch in log["changes"]:
            print(f"  {ch['description']}")
        print(f"QA: errors {log['qa_before']['errors']} -> {log['qa_after']['errors']}, "
              f"warnings {log['qa_before']['warnings']} -> {log['qa_after']['warnings']}")
        for f in log["remaining_findings"]:
            print(f"  remaining [{f['severity']}] {f['check']} {f['element']}: {f['message']}")
        print(f"Change log: {log['change_log']}")
        return 0

    try:
        result = run_checks(model, load_criteria(args.criteria), args.network, args.surface)
    except (KeyError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if len(model.surfaces) > 1 and not args.surface:
        print(f"note: {len(model.surfaces)} surfaces in file and none chosen with --surface; "
              "cover is estimated from rim elevations.", file=sys.stderr)

    print(to_json(result) if args.json else console_table(result))
    if args.out:
        out = Path(args.out)
        suffix = out.suffix.lower()
        if suffix == ".xlsx":
            write_xlsx(result, out)
        elif suffix == ".csv":
            write_csv(result, out)
        elif suffix == ".json":
            out.write_text(to_json(result))
        else:
            print(f"error: unknown report type '{suffix}' (use .xlsx, .csv or .json)", file=sys.stderr)
            return 2
        print(f"\nReport written to {out}", file=sys.stderr)
    return 1 if result["summary"]["errors"] else 0


def _more(args) -> int:
    import json
    from . import documents as D
    from .criteria_profile import approve, coverage, load_profile, profile_from_template, validate

    if args.cmd == "read":
        doc = D.read(args.source)
        print(f"{doc.name} [{doc.kind}] {len(doc.chunks)} chunks, sha256 {doc.sha256[:12]}")
        for w in doc.warnings:
            print(f"warning: {w}")
        for c in doc.chunks:
            print(f"  {c.locator:55} | {c.text}")
        return 0

    if args.cmd == "criteria":
        if args.ccmd == "table":
            if Path(args.out).exists():
                raise ValueError(f"{args.out} already exists")
            doc = D.read(args.source)
            prof, warnings = profile_from_template(doc)
            Path(args.out).write_text(prof.to_yaml())
            for w in warnings:
                print(f"warning: {w}")
            for r in prof.rules:
                print(f"  {r.id}: {r.limit} = {r.value:g} {r.unit}  ({r.conditions()})  <- {r.citation.short()}")
            print(f"Draft profile written to {args.out} (not approved yet)")
            return 0
        prof = load_profile(args.profile)
        if args.ccmd == "coverage":
            cov = coverage(prof, landxml.load(args.model))
            for g in cov["gaps"]:
                print(f"  no rule: {g}")
            for a in cov["ambiguous"]:
                print(f"  ambiguous: {a}")
            if not cov["gaps"] and not cov["ambiguous"]:
                print("Every pipe has a rule for every design limit.")
            return 0
        docs = [D.read(s) for s in args.source]
        v = validate(prof, docs)
        for r in v["rules"]:
            mark = "ok " if r["status"] == "grounded" else "!! "
            print(f"  {mark}{r['id']}: {r['limit']} = {r['value']:g} {r['unit']} ({r['applies_to']}) <- {r['citation']}")
            for n in r["notes"]:
                print(f"       {n}")
        for pb in v["problems"]:
            if ":" in pb and "same limit" in pb:
                print(f"  !! {pb}")
        if args.ccmd == "validate":
            print("All rules are grounded in their sources." if v["ok"] else f"{len(v['problems'])} problem(s).")
            return 0 if v["ok"] else 1
        if not v["ok"]:
            print("Not approved: fix the problems above first.", file=sys.stderr)
            return 1
        if Path(args.out).exists():
            raise ValueError(f"{args.out} already exists")
        prof.documents = [{"name": d.name, "source": d.source, "sha256": d.sha256} for d in docs]
        approve(prof, args.approved_by, "named on the command line")
        Path(args.out).write_text(prof.to_yaml())
        print(f"Approved criteria written to {args.out}")
        return 0

    from .qto import bid_table, load_pay_map, quantities, validate_pay_map, write_bid_xlsx
    if args.cmd == "qto":
        for g in quantities(landxml.load(args.file), args.network):
            print(f"  {g.label:42} {g.quantity:10.1f} {g.unit}   {', '.join(g.elements)}")
        return 0

    if args.cmd == "bid":
        model = landxml.load(args.file)
        name, items = load_pay_map(args.map)
        docs = [D.read(s) for s in args.source]
        groups = quantities(model, args.network)
        v = validate_pay_map(items, docs, groups)
        if not v["ok"]:
            for pb in v["problems"]:
                print(f"  !! {pb}", file=sys.stderr)
            return 1
        rows = bid_table(groups, items)
        for r in rows:
            print(f"  {r['item']:14} {r['description'][:46]:46} {r['quantity']:>8} {r['unit']}")
        for g in v["unmapped"]:
            print(f"  NOT MAPPED: {g['label']} {g['quantity']} {g['unit']} ({', '.join(g['elements'])})")
        if args.out:
            if Path(args.out).exists():
                raise ValueError(f"{args.out} already exists")
            write_bid_xlsx(rows, groups, v["unmapped"], {"model": args.file, "pay-item map": name,
                                                         "pay-item sources": ", ".join(args.source)}, args.out)
            print(f"Bid table written to {args.out}")
        return 0

    if args.cmd == "verify":
        from . import verify as V
        log = V.load_log(args.change_log)
        r = V.verify(log, landxml.load(args.before or log["source_file"]), landxml.load(args.export),
                     load_criteria(args.criteria), args.tolerance)
        print(json.dumps(r, indent=2, default=str) if args.json else V.summary_text(r))
        if args.out:
            if Path(args.out).exists():
                raise ValueError(f"{args.out} already exists")
            Path(args.out).write_text(json.dumps(r, indent=2, default=str))
            print(f"\nVerification record written to {args.out}")
        return 0 if r["ok"] else 1

    if args.cmd == "payitem":
        from . import paylib
        lib = paylib.load(args.library)
        if args.pcmd == "remember":
            mats = [m.strip() for m in args.materials.split(",") if m.strip()]
            e = paylib.remember(lib, args.catalog, args.item, args.description, args.unit,
                                {"kind": args.kind, "shape": args.shape, "diam_in": args.diam, "materials": mats,
                                 "struct_type": args.struct_type}, args.by, "named on the command line", args.note)
            print(f"Saved {e.id}: {e.item} {e.unit} ({e.catalog}) in {lib.path}")
            return 0
        if args.pcmd == "list":
            for e in lib.entries:
                if args.catalog and e.catalog.upper() != args.catalog.upper():
                    continue
                flag = f"  [superseded by {e.superseded_by}]" if e.superseded_by else ""
                print(f"  {e.id} {e.catalog} {e.item} {e.unit} {e.match}  by {e.provided_by} {e.provided_at[:10]}{flag}")
            return 0
        mapped = load_pay_map(args.map)[1] if args.map else []
        res = paylib.suggest(quantities(landxml.load(args.file)), lib, args.catalog,
                             [D.read(s) for s in args.source], mapped)
        for sgg in res["suggestions"]:
            print(f"  {sgg['item']} {sgg['unit']} {sgg['description']}  <- {sgg['basis']}")
        for g in res["still_unmapped"]:
            print(f"  STILL NO PAY ITEM: {g['label']} {g['quantity']} {g['unit']} -> ask the engineer")
        return 0

    if args.cmd == "diff":
        from .diff import compare, summary_text
        items = load_pay_map(args.map)[1] if args.map else None
        d = compare(landxml.load(args.before), landxml.load(args.after), args.network, items,
                    load_criteria(args.criteria))
        print(json.dumps(d, indent=2, default=str) if args.json else summary_text(d))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
