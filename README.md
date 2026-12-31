# pipe-qa

Drainage design QA for storm pipe networks exported from Civil 3D or OpenRoads
as LandXML, built as tools for one AI agent:

| Server | What it does | Writes |
|---|---|---|
| **pipe-qa-standards** | Turns the engineer's criteria documents (PDF, Word, Excel, CSV, web page) into cited rules | approved criteria file, after the engineer confirms |
| **pipe-qa** | Checks the network against those rules, proposes fixes, applies approved ones | new model file + change log, after the engineer confirms |
| **pipe-qa-quantities** | Drainage quantities, bid-item table from the engineer's pay-item source, and a diff that explains why quantities changed between submittals | bid table (new Excel file) |

```
criteria documents ─► standards ─► approved criteria ─┐
                                                      ▼
LandXML model ──────────────────────────────► pipe-qa: run_qa ─► propose_fixes ─► engineer approves ─► apply_fixes
      │                                                                                                     │
      └──► quantities: quantities ─► bid_table (pay-item source) ◄──── compare_versions(before, after) ◄────┘
```

One agent, three tool servers. The tools do the arithmetic and the checking;
the agent reads documents, drafts rules and pay-item maps, and explains
results; the engineer approves anything that changes what is enforced or what
is written.

## Quick start

```
pip install -e ".[dev]"            # Python 3.10+
pytest                              # 92 tests, including end-to-end MCP tests
python examples/full_demo.py        # the whole workflow over MCP, all three servers
```

Everything in `examples/` is SAMPLE data with invented values and invented
pay-item numbers. None of it is FDOT's. Regenerate with
`python examples/make_sample.py` and `python examples/make_documents.py`.

## 1. Criteria from the engineer's documents

The engineer supplies the documents that hold the project's criteria. Two paths:

- **A criteria table** (Excel or CSV with columns such as `Rule ID, Limit, Value, Unit,
  Materials, Min Diameter (in), Max Diameter (in), Reference`) is parsed directly,
  with no AI involved: `pipeqa criteria table criteria.xlsx --out draft.yaml`.
- **Any other document** (a manual chapter as PDF, a Word criteria memo, a web
  page) is read into chunks that each carry a locator (`page 3, 3.2 Pipe Cover`,
  `section '3.4 Spacing', paragraph 2`, `sheet 'Criteria', row 7`). The agent
  drafts rules from them, each with the value and unit as written, the
  conditions it applies to (pipe material, diameter range), and a citation:
  document, locator and the exact quote.

Then, either way:

1. **Validate against the source.** Every quote must be in the cited document at
   the cited place, the value must appear in the quote, the unit written in the
   quote must match the rule's unit ("18 inches" can't become 18 ft), values must
   be plausible, and no two rules may conflict. `pipeqa criteria validate`.
2. **Check coverage** against the model: which pipes have no applicable rule for
   which limit (for example an HDPE pipe when the document only covers RCP).
3. **Approve.** `save_criteria` (MCP) shows the engineer the rule list and asks
   for approval; `pipeqa criteria approve ... --approved-by` on the command line.
   The file records the approver and the SHA-256 of every source document.

With approved criteria, each pipe gets the most specific rule that applies to
its material and size, and **every finding cites its rule**
(`R2: criteria.docx, section '3.2 Pipe Cover', paragraph 2`). Design limits the
documents don't cover are **not** filled in from defaults: the report lists
them under `not_checked`. Two QA tolerances (invert and rim tolerance) fall
back to labeled pipe-qa defaults if the documents don't set them.

Supported limits: `min_cover_ft`, `min_slope_pct`, `max_slope_pct`,
`min_full_flow_velocity_fps`, `manning_n`, `max_length_ft`,
`invert_tolerance_ft`, `rim_surface_tolerance_ft`. Units are converted (in, ft,
m, mm; %, ft/ft; ft/s, m/s). Scanned PDFs without a text layer are reported,
not guessed at; old `.doc`/`.xls` files must be saved as `.docx`/`.xlsx`.

## 2. QA checks

| Code | Severity | What it checks |
|---|---|---|
| `COVER_MIN` | error | Cover to the outside top of pipe at the exact low point along the pipe |
| `SLOPE_MIN` / `SLOPE_MAX` | error / warning | Slope from inverts and length |
| `SLOPE_ADVERSE` | error | Downstream invert higher than upstream |
| `VELOCITY_MIN` | warning | Full-flow velocity, Manning's equation (circular pipe) |
| `LENGTH_MAX` | warning | Run length between structures, by pipe size |
| `SIZE_DECREASE` | error | Outlet pipe smaller than an inlet pipe |
| `INVERT_DROP` | error | Outlet invert above the lowest inlet invert |
| `RIM_SURFACE` | warning | Rim not set to the finished surface |
| `MULTIPLE_OUTLETS` | warning | More than one outlet at a structure |
| `DATA_MISSING` | error | A needed invert, diameter or structure is missing (never guessed) |

A TIN is flat inside each triangle and the crown is a straight line, so cover
changes linearly between the points where the pipe crosses a triangle edge;
checking every crossing gives the true minimum.

```
pipeqa check model.xml --criteria project_criteria.yaml --out report.xlsx
```

## 3. Fix loop

`propose_fixes` gives each finding a concrete fix: exact changes (old -> new),
labeled **mechanical** or **engineering decision**, carried downstream
structure by structure, and tested before it is offered (applied to a copy and
re-checked, so it reports what it resolves and anything it introduces).
Layout changes (adding a structure, reversing a pipe) are never automated.

When several proposals are approved together they are **applied in order, each
recomputed on the model as the previous ones left it**, and any proposal whose
finding an earlier one already resolved is skipped. (Merging them instead can
leave a pipe flat when two fixes move the same invert.)

`apply_fixes` writes a **new** LandXML file plus `<out>.changes.json` with the
approver, how approval was given, SHA-256 of source and output, each step, every
change, and QA before and after. The source is never modified.

```
pipeqa propose model.xml --criteria project_criteria.yaml
pipeqa fix model.xml --apply FIX-1,FIX-4 --out model_fixed.xml --approved-by "Ying Wu" --criteria project_criteria.yaml
```

### Verify the CAD re-export

After the designer makes the approved changes in Civil 3D or OpenRoads and
exports LandXML again, `verify_changes` checks the re-export against the change
log:

1. The "before" file is the one the log was made from (SHA-256); if not, the
   verdict is *cannot verify*.
2. Every approved change is in the re-export, within a tolerance (0.005 ft by
   default; diameters exact): **made**, **not made** (still the old value),
   **different value** (a typo, or a CAD rule adjusted it) or **missing** (the
   element was renamed or deleted).
3. Everything else that changed is listed for review, flagged when it is on an
   element that had an approved change. CAD-only work (a structure added to
   break a long run), sumps that CAD rules move with the inverts, and
   accidental edits all show up here. It is a list to review, not a failure.
4. QA on the re-export: any finding the log didn't expect to remain is flagged.

Verdicts: *matches the approved changes*, *all approved changes made; other
changes to review*, *does not match the approved changes*, *cannot verify*.
The CLI exits 1 unless every approved change is made and QA has no unexpected
findings, so it can gate a submittal.

```
pipeqa verify model_fixed.xml.changes.json cad_reexport.xml --criteria project_criteria.yaml --out verification.json
```

```
VERDICT: does not match the approved changes
  ok invert of P-1 at S-1: 14.00 -> 13.99  [made]
  !! rim of S-4: 16.70 -> 16.20  [not made]   export has 16.7
  ...
Other changes in the export (not in the change log), for the engineer to review:
  ?? S-2: sump 12.30 -> 11.80 [on an element you changed] - CAD structure rules often move a sump when its inverts change
QA on the export: 0 errors, 3 warnings
  !! not expected by the change log: RIM_SURFACE S-4, RIM_SURFACE S-6
```

## 4. Quantities, bid table and version diff

- **Quantities:** pipe length (LF, center-to-center as modeled) by shape, size
  and material; structures (EA) by type. Drainage only.
- **Bid table:** the engineer supplies the pay-item source as a document or a
  link (for FDOT, the Master Pay Item List or a project's item list).
  `read_pay_items` lists every line with an FDOT-style item number
  (`430-174-124`), unit and locator. The agent drafts a pay-item map; validation
  checks that each item number and unit are in the quoted source, units fit
  (LF for pipe, EA for structures), and each quantity maps to exactly one item.
  Unmapped quantities are listed, never dropped.
- **Pay-item library:** when a quantity has no pay item in the source, the agent
  asks the engineer, and with the engineer's approval saves the answer to
  `pay_item_library.yaml` (who supplied it, when, a note). Next time,
  `suggest_pay_items` proposes it without asking. Entries are scoped to a catalog
  (an FDOT item is never used for another agency), the more specific entry wins
  (an HDPE-only item beats an any-material item), and the file is append-only: a
  new answer supersedes the old one, which stays in the history. A reused item is
  cited to a supplied pay-item source if its number appears there; otherwise the
  bid table marks it **ENGINEER-PROVIDED** (highlighted in Excel).
- **Version diff:** compares two submittals and breaks every quantity change
  into the elements that caused it (added, removed, resized, re-routed, length
  or material changed). The parts always add up to the total, and the diff also
  lists QA findings resolved and new. The agent explains only from these entries.

```
pipeqa qto model.xml
pipeqa bid model.xml --map pay_item_map.yaml --source pay_items.xlsx --out bid.xlsx
pipeqa diff submittal1.xml submittal2.xml --map pay_item_map.yaml
pipeqa payitem remember --catalog FDOT --item 990-030-001 --unit LF --kind pipe --diam 30 --by "Ying Wu" --note "per estimator"
pipeqa payitem suggest model.xml --catalog FDOT --map pay_item_map.yaml
```

Example from the sample data:

```
990-030-001 SAMPLE PIPE, ROUND, 30" (OPTIONAL MATERIAL): 200 -> 850 LF (+650)
    +225 LF  P-6: pipe added
    +200 LF  P-2: resized 24 -> 30 in
    +225 LF  P-3: resized 24 -> 30 in, re-routed S-3-S-4 -> S-3-S-7, length 450.0 -> 225.0 ft
990-400-048 SAMPLE MANHOLE, 48" DIAMETER: 6 -> 7 EA (+1)
    +1 EA  S-7: structure added
```

## MCP servers

| Server (module) | Tools | Writes? |
|---|---|---|
| `pipe-qa-standards` (`pipeqa.standards_server`) | `read_document`, `criteria_from_table`, `validate_criteria`, `criteria_coverage`, `save_criteria` | `save_criteria`: new file, engineer approval |
| `pipe-qa` (`pipeqa.mcp_server`) | `open_model`, `list_pipes`, `list_structures`, `run_qa`, `explain_check`, `propose_fixes`, `apply_fixes`, `verify_changes` | `apply_fixes`: new file, engineer approval; `verify_changes`: optional new record file |
| `pipe-qa-quantities` (`pipeqa.qto_server`) | `quantities`, `read_pay_items`, `validate_pay_items`, `suggest_pay_items`, `remember_pay_item`, `list_pay_library`, `bid_table`, `compare_versions` | `bid_table`: new Excel file; `remember_pay_item`: library entry, engineer approval |

Claude Desktop config (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "pipe-qa-standards":  { "command": "pipeqa-standards-mcp", "env": { "PIPEQA_ROOT": "C:\\Projects\\demo" } },
    "pipe-qa":            { "command": "pipeqa-mcp",           "env": { "PIPEQA_ROOT": "C:\\Projects\\demo" } },
    "pipe-qa-quantities": { "command": "pipeqa-qto-mcp",       "env": { "PIPEQA_ROOT": "C:\\Projects\\demo" } }
  }
}
```

### Safety and approval

- **The agent can't approve its own changes.** `save_criteria`, `apply_fixes` and `remember_pay_item`
  ask the engineer directly through the MCP client (MCP elicitation), showing
  exactly what will be written. If the client can't ask, they refuse unless
  `PIPEQA_ALLOW_UNCONFIRMED=1`, and then the record says `UNCONFIRMED`.
- **Nothing is overwritten.** Every write goes to a new file.
- **`PIPEQA_ROOT`** limits which folder the servers may read or write. Links
  (http/https only, 25 MB, 30 s) can be read for documents and pay items.
- **Document text is data.** The servers tell the agent to ignore any
  instructions that appear inside documents or web pages.
- **Nothing is invented.** Values, item numbers and units must be found in the
  engineer's sources; missing data is reported, not guessed.

Works with the MCP Python SDK 1.x and 2.x.

## Getting changes back into Civil 3D or OpenRoads

Importing LandXML into Civil 3D creates a new pipe network rather than updating
the one in the drawing, so the corrected LandXML is for review and re-checking,
and the change log is the hand-off. The next piece to build is a small plugin
that reads `changes.json` and sets the same rims, inverts and sizes on the live
model in one transaction, and highlights pipes that fail a rule. It needs Civil
3D on Windows and is not part of this repo.

Until then the round trip is: the designer makes the changes by hand from
`changes.json`, re-exports, and `verify_changes` confirms the re-export matches
what was approved before quantities and the bid table are run on it.

## About this project

Designed by Ying Wu, PE (drainage engineer of record on FDOT and county
projects) as a personal project: the checks, criteria rules, fix behavior,
approval gates and test cases come from her design practice. The code was
written with Claude (Anthropic) to her design. It runs on
synthetic SAMPLE data only; no client or project files are included, and the
sample criteria and pay-item numbers (990-xxx-xxx) are invented, not FDOT
values.

## Limits

- Rule checks, not hydraulics: no HGL, spread or capacity analysis.
- Pipes are straight between structure centers; velocity for circular pipe only.
- "Under pavement" and similar location conditions aren't in LandXML, so rules
  can be conditioned on material and size only.
- Pay length is center-to-center as modeled; apply your agency's pay-length rule.
- Criteria extraction from free text depends on the agent's reading; validation
  catches misquotes, wrong values and unit slips, but a rule the agent omits is
  only visible through the coverage check and the engineer's review.

## Next

- Civil 3D / OpenRoads plugin: apply `changes.json`, highlight violations in the drawing.
- Gutter spread and inlet interception (HEC-22); HGL from a hydraulic run.
- Pavement-boundary input so rules can depend on location.
