# Class profiles for vw_import_pdf

A profile maps what the PDF importer recognises (roles) to your Vectorworks class names,
per phase: EX (existing), CN (new construction), DE (demolition).

Roles: `wall`, `detail` (fixtures, appliances, other thin linework), `pattern` (hatches, greys),
`col` (columns), `text`, `prop` (property line), `door` (leaves), `swing` (door swing arcs),
`ovhd` (dashed overhead lines), `glaz` (window glass), `frame` (window frames/mullions),
`walo` (parapets, low walls, outlines), `mlwk` (millwork: counters, vanities). A role a profile
leaves out is not sorted out (it stays with walls or fixtures).

- `ncs.json` - public default, US National CAD Standard style names.
- Your own: copy `ncs.json` to `../../private/profiles/<name>.json`, rename the classes to your
  office template, and set `"class_profile": "<name>"` in `../../private/config.json`.
  `private/` is never published.
- `create_missing_classes`: true creates classes the file lacks; false refuses and lists them
  (safer with a fixed office template).
