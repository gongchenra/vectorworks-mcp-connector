# Changelog

## Changes in 2.13.0 (2026-12-18) - tidy the toolbox
- `vw_inspect(layer, detail)` replaces `vw_document_info`, `vw_list_objects` and `vw_class_check`.
  detail="short": file, active layer/class, layers, class count, selection, units, object counts
  by class. detail="full": adds the class list, object types per class and the class-style check.
- `vw_inspect_object(limit, max_value)`: everything readable about the selected object(s) - type,
  class, layer, name, size, symbol, text, wall style/thickness/height, plug-in name and every
  record field with its value. Use it to learn the real field names of doors, windows and
  title blocks.
- `vw_api_help(names, search, docs)`: checks Vectorworks function names in the running Vectorworks
  (exact spelling, correct capitalisation, close matches) and returns the official reference page
  from github.com/Vectorworks/developer-scripting (cached in `cache/api_docs/`).
- `vw_stop_listener` removed: direct mode has no listener. If the old v1 listener is running,
  `vw_ping` says so; click Cancel in its box in Vectorworks to stop it.
- Listener: new helper `inspect_object(h)` for `run_python`; walls are listed as "wall".
- `vw_qa`: compares any job / permit / DOB / project number field across sheets, whatever
  the title block calls it (for example "Project. No." or "Job No.").

## Changes in 2.12.0 (2026-12-10) - real walls (test)
- Real walls: vw_import_pdf / vw_import_image take real_walls=True (and wall_height): the
  wall shapes become Vectorworks walls - straight pieces with centreline and thickness
  (tools/wall_lines.py), thickness snapped to 4.5 / 6 / 8 / 12 in when within 2 in, joined
  with JoinWalls (L-join = modifier 2, T-join = 1; tested). Parts of the shapes no wall
  covers stay as shapes. Report: pieces, joins, total length, thicknesses, share covered.
  First results: a picture plan gave 57 walls / 25 corners joined; a vector PDF plan gave
  197 walls / 80 joins, 73% of the shapes covered. T-joins still rare.
- draw_trace never touches the previous object when Vectorworks makes nothing (zero-length
  lines did this), and skips zero-size shapes.
- vw_selftest: cases can set real_walls.

## Changes in 2.11.0 (2026-12-10) - preview layer
- Preview layer: vw_draw_trace, vw_import_pdf and vw_import_image (draw=True) now draw on
  "CLAUDE PREVIEW - <layer>" (same scale as the real layer) unless preview=False. New tool
  vw_preview: status / apply (moves the objects onto the real layer, classes and run IDs
  kept, removes the preview layer) / discard. Claude applies only after you approve.
- Checks by numbers: every draw reports counts by class and the drawn extent (box, size in
  feet) to compare with the source.
- vw_selftest live checks preview draw + apply.
- Run stamps are no longer overwritten when objects are moved between layers.
- Tested, not adopted: exporting a sheet to PDF from a script (AcquireExportPDFSettingsAndLocation
  + OpenPDFDocument + ExportPDFPages) wrote "<file name>.pdf" to the Desktop, ignoring the
  path given, and did not export the sheet asked for. PDF checks wait for a reliable way.

## Changes in 2.10.1 (2026-12-03)
- New tool vw_qa: read-only QA of the open file's sheet set (title blocks, page numbers,
  sheet index vs sheets, references to missing sheets, code editions, drawing labels).
  Code: tools/qa_sheets.py. Changes nothing in the file.

## Changes in 2.10.0 (2026-12-03)
- New tool vw_selftest: runs the importers on saved test plans (private/regression_cases.json)
  and compares with saved answers (PASS / CHANGED); live=True also checks drawing, run IDs,
  revert, the file guard and refusals in a scratch file. Run it after every update.
- Safe helpers in run_python: text(x, y, s, cls, layer, size, font, just, valign) forces font
  and size; arc_bbox(cx, cy, r, start, sweep) works on sheet layers. Code that uses
  ArcByCenter, SymbolToGroup or CreateText runs but gets a TIP with the safer way.

## Changes in 2.9.0 (2026-12-03) - safety
- Hard file guard: run_python, vw_draw_trace, vw_import_pdf/vw_import_image (draw) and
  vw_runs take file="<name>.vwx" and refuse if another file is open. Without file=, they
  refuse when you switched files since Claude's last command, until Claude names the file.
- Run IDs: every object a command adds gets a hidden record "Claude Run" (run id, tool,
  time). New tool vw_runs lists the runs in the open file and removes one run on request.
- UndoOff is refused. Undo test (2026-12-03): one Cmd+Z removed TWO back-to-back Claude
  commands - Vectorworks merges them into one undo step (the Mac Edit menu shows no step
  names). To take back one command, use vw_runs(revert=<run id>) instead of Cmd+Z.

## Changes in 2.8.1 (2026-12-03)
- vw_import_image v0.2: thin drawn lines (door leaves, fixtures, text) are filtered by their
  own width, so walls no longer join up with them (a test plan came out as one outline with
  the rooms as holes); straightened outlines are repaired before drawing.
- draw_trace reports how many objects actually arrived in the file and warns if it differs.

## Changes in 2.8.0
- New tool vw_import_image: draft a plan from a picture (JPG/PNG/WEBP, screenshot, scanned
  PDF page). Walls are found by their fill colour and drawn as closed shapes, straightened;
  scale from reference lengths or the overall size; doors and glass are read by Claude from
  zoomed crops (crop=...) and passed in items. Preview first, then draw=True. Code:
  tools/image_plan.py (needs opencv, added to the server's dependencies - quit and reopen
  Claude once after upgrading).
- vw_import_pdf's description now lists the v0.7 steps.

## Changes in 2.7.0
- PDF import v0.7: wall lines are joined into closed wall shapes, one shape per connected
  run of wall (corners and T's are one shape; walls stop at openings). Hatch lines inside
  the walls are left out. Code: tools/walls.py (needs shapely, added to the server's
  dependencies - quit and reopen Claude once after upgrading). Without shapely the step is skipped.
- draw_trace draws a shape with holes (a core wall around shafts) as one object.
- Dashed door swings with longer dashes, or drawn in a wall pen (AutoCAD sets), now become
  single arcs too (second pass, full-size doors only: radius 24 in or more).

## Changes in 2.6.0
- Class names for `vw_import_pdf` moved out of the code into **class profiles**:
  `tools/profiles/ncs.json` (public default, US National CAD Standard style names, creates
  missing classes) or your own in `private/profiles/`. See `tools/profiles/README.md`.
- `private/config.json` picks your profile (`class_profile`) and default layer
  (`default_layer`). Without it: the `ncs` profile and the active layer.
- `draw_trace`: empty layer = active layer; `create_classes=True` creates missing classes.
- Office-specific names and personal paths removed from the code and docs.

## Changes in 2.5.0
- Zoom fixed. `zoom_to`/`vw_zoom` sized the view from the whole screen (1440 x 900 pt)
  and a guessed 127.7 ppi, so it zoomed ~1.5x too far in. Now it uses a measured
  calibration of the drawing area, stored in `zoom_calibration.json` (25% on 1/4" shows
  about 118.7' x 71.7'). Tested: a 40' box at fill 0.5 shows 80' across.
  Re-calibrate after changing palettes/monitor: read the rulers, then
  `calibrate_zoom(<visible width in>, <visible height in>)`.
- The toolbar zoom % does not refresh after a scripted zoom; trust the rulers.
- File guard: if the active file changed since Claude's last command, results start with
  a NOTE and zooming refuses once, so Claude can't move the view of a file you switched to.
- 1.5 s pause before zoom screenshots (0.8 s gave stale pictures).

## Changes in 2.4.0
- `vw_diff` speed fix for big files. Above 20,000 objects (`VW_MCP_DIFF_BIG`), Claude's
  commands are no longer fingerprinted before and after - on a 537k-object file that
  added about 10 s to every command. In those files the diff includes Claude's own
  changes, labelled, with a count of Claude's commands. Small files work as before.
- `vw_diff(layer="...")` now reads only that layer - fast in any file.
- Measured: ~7 microseconds per object to fingerprint.

## Changes in 2.3.0
- `vw_import_pdf` clean-up step (`tools/refine.py`): touching pieces joined into one object
  (test plan: 14,051 -> 10,192 objects); dashed rows rebuilt as single lines in the overhead
  class; door swings, solid or dashed, become true arcs in the swing class (38 on the test plan); door
  leaves go to the door class. Fixtures and appliances stay in the detail class.
- Scale check reads stair treads in either direction.
- PDF tool code reloads on every call: updating `tools/` needs no Claude restart.
- Preview lists the set as a summary ("vector plan pages: 12-30") instead of every page.

## Changes in 2.2.0
- New tool `vw_import_pdf`: brings the real linework of a CAD-exported (vector) PDF plan
  into Vectorworks in your classes (EX / CN / DE sets), at the drawing's scale.
  Two steps: preview (counts + picture, nothing drawn), then draw (one undo step).
- Workflow: drop the PDF in a folder Claude can reach (e.g. `~/Documents/plans/`),
  tell Claude the file, page, scale, and existing/new.
- Code in `tools/pdf_vectors.py` (also runs from Terminal). Needs PyMuPDF and Pillow,
  which uv installs on the first start after this update (can take a minute).
- `vw_draw_trace` now deselects what it drew.
- v0 limits: doors, swings, millwork, fixtures all go to the detail class; dashed lines arrive as
  short pieces; scans have no vectors.

## Changes in 2.1.0
- New tool `vw_diff`: what you changed since Claude last looked - added, deleted, moved,
  resized, re-classed, moved to another layer, pen restyled, text edited - with counts by
  class and layer. Claude's own commands are folded in as they run, so only your edits
  show. Helpers `diff()` and `snapshot()` in `run_python`.
- Snapshots are saved per file in `snapshots/` and keyed by object UUID, so they survive
  quitting Vectorworks. `vw_diff(reset=True)` starts a fresh baseline.
- Limit: an object you draw and then re-class before Claude looks shows only as "added".

## Changes in 2.0.0
- Direct mode via "run VectorScript" -> PythonExecute: no listener to start, no Cancel to
  get Vectorworks back. Tested live: read, draw + delete, zoom + screenshot. Falls back to the
  listener loop while it runs (lock file `~/.vw_mcp_listening`).
- `state` persists across commands for the whole Vectorworks session, and survives updates
  to `vw_listener.py`.
- Log entries now record which tool ran, and the mode.
- Clear errors for: Vectorworks not open, Automation permission missing, timeout (often a
  dialog open in Vectorworks).
- A one-off test (not included) proved direct mode works before it became the default.

## Changes in 1.3.0
- New tool `vw_zoom`: pan/zoom to an area (document units) or to a layer, then screenshot.
- New helpers `zoom_to`, `zoom_layer`. Zoom assumes 127.7 screen points per inch at 100% (MacBook Pro); on other screens set `VW_MCP_PPI`, or `state['ppi']` per session.

## Changes in 1.2.0
- New tools: `vw_screenshot`, `vw_list_objects`, `vw_class_check`, `vw_draw_trace`.
- Helpers preloaded in `run_python`: `draw_in`, `by_class`, `find_in_box`, `list_objects`, `class_check`, `draw_trace`.
- Active layer/class restored after every command; crash-prone calls refused; command log; version check; clearer errors; status box shows last command and auto-stop countdown; no hard-coded user name in the palette script.
