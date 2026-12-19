"""
Sheet-set QA checker (read-only)  (connector tool, v0.1, 2026-12-03)
=====================================================================

Runs INSIDE Vectorworks (imported by the listener; called by vw_qa). Changes nothing.
Reads the sheet layers, title blocks, sheet-index worksheets, all text and drawing labels,
and lists findings:
  fix    - very likely wrong (duplicate numbers, placeholders, index vs sheets mismatch)
  check  - may be right, worth a look (references to sheets not in this set, mixed code years)
  info   - for the record (code editions cited, sheet counts)
Each finding names the sheet and, where there is one, the object's position, so Claude can
zoom to it.
"""
import re

SHEET_NO = re.compile(r"(?<![\w-])([A-Z]{1,2}-\d{3}(?:\.\d{2})?)(?![\w-])")
CODE = re.compile(r"\b((?:19|20)\d\d)\s+(?:NEW YORK CITY|NYC)\s+([A-Z ]{3,40}?CODE)\b|"
                  r"\b((?:19|20)\d\d)\s+(NYCECC|NYCBC|NYCPC|NYCFGC|NYCMC|IECC|IBC|ASHRAE 90\.1)\b", re.I)
PLACEHOLDER = re.compile(r"#{3,}|X{4,}|\?\?|TBD|^\s*$", re.I)
OTHER_JOB = re.compile(r"JOB\s*(?:NO|NUMBER|#)|\b(?:19|20)\d\d\s+ALT|\b(?:19|20)\d\d\s*$|PRIOR|PREVIOUS|"
                       r"EXISTING DRAWINGS|BY OTHERS", re.I)


def _norm_no(s):
    return re.sub(r"\.00$", "", s.strip().upper())


def _norm_title(s):
    return re.sub(r"\s+", " ", (s or "").replace("\r", " ").strip().upper())


def _center(vs, h):
    try:
        (x0, y0), (x1, y1) = vs.GetBBox(h)
        return [round((x0 + x1) / 2, 2), round((y0 + y1) / 2, 2)]
    except Exception:
        return None


def run(vs, energy_code_year=None):
    F = []

    def add(sev, sheet, msg, where=None, obj=None):
        e = {"sev": sev, "sheet": sheet, "msg": msg}
        if where:
            e["at"] = where
        if obj:
            e["object"] = obj
        F.append(e)

    # ---- sheet layers, in order, split into sets by divider sheets ("---", "----PLUMB----")
    sheets, sets, cur = [], [], []
    h = vs.FLayer()
    while h:
        if vs.GetObjectVariableInt(h, 154) == 2:
            num, title = vs.GetLName(h), vs.GetObjectVariableString(h, 159)
            if num.startswith("---") or (vs.NumObj(h) == 0 and title.startswith("-")):
                if cur:
                    sets.append(cur)
                cur = []
            else:
                s = {"num": num, "title": title, "layer": h}
                sheets.append(s)
                cur.append(s)
        h = vs.NextLayer(h)
    if cur:
        sets.append(cur)
    by_no = {}
    for s in sheets:
        by_no.setdefault(_norm_no(s["num"]), []).append(s["num"])
    for k, v in by_no.items():
        if len(v) > 1:
            add("fix", ", ".join(v), "Duplicate sheet number %s" % k)
    have = set(by_no)

    # ---- title blocks
    REC, PRJ = "Title Block Sheet Data", "Title Block Project Data"
    tbs = []
    vs.ForEachObject(lambda o: tbs.append(o), "(R IN ['%s'])" % REC)
    rh = vs.GetObject(REC)
    fields = [vs.GetFldName(rh, i) for i in range(1, vs.NumFields(rh) + 1)] if rh else []
    tb_by_layer, values = {}, {}
    for o in tbs:
        ln = vs.GetLName(vs.GetLayer(o))
        d = {f: (vs.GetRField(o, REC, f) or "") for f in fields}
        tb_by_layer.setdefault(ln, []).append((o, d))
        for f, v in d.items():
            values.setdefault(f, {}).setdefault(v, []).append(ln)
    for s in sheets:
        lst = tb_by_layer.get(s["num"], [])
        if not lst:
            add("fix", s["num"], "No title block on this sheet")
            continue
        if len(lst) > 1:
            add("check", s["num"], "%d title blocks on this sheet" % len(lst))
        o, d = lst[0]
        where = _center(vs, o)
        if d.get("Sheet Number") and _norm_no(d["Sheet Number"]) != _norm_no(s["num"]):
            add("fix", s["num"], "Title block sheet number %r differs from the sheet layer" % d["Sheet Number"], where)
        if d.get("Sheet Title") and _norm_title(d["Sheet Title"]) != _norm_title(s["title"]):
            add("fix", s["num"], "Title block title %r differs from the sheet layer title %r"
                % (d["Sheet Title"], s["title"]), where)
        if d.get("Sheet Title") and re.search(r"\S\s{2,}\S", d["Sheet Title"]):
            add("check", s["num"], "Sheet title has extra spaces: %r" % d["Sheet Title"], where)
        for f, v in d.items():
            if re.search(r"JOB|PERMIT|APPLICATION", f, re.I) and v and PLACEHOLDER.search(v):
                add("fix", s["num"], "%s is a placeholder: %r" % (f, v), where)
        dt, plot = d.get("Date", ""), d.get("Current Plot Date", "")
        y1 = re.search(r"(\d{2,4})\s*$", dt)
        y2 = re.search(r"(\d{4})\s*$", plot)
        if y1 and y2:
            yy = int(y1.group(1)) % 100
            if yy != int(y2.group(1)) % 100:
                add("check", s["num"], "Sheet date %s is not in the plot year %s - last year's date?"
                    % (dt, y2.group(1)), where)
    # fields that should be the same on every sheet
    # plus any job / permit / DOB / project number field, whatever the title block calls it
    same = ["Date", "Drawn By", "Project ID"]
    same += sorted(f for f in values if f not in same and
                   re.search(r"\b(DOB|JOB|PERMIT)\b|\bPROJECT\W*(NO|NUM|ID|#)", f, re.I))
    for f in same:
        vals = values.get(f, {})
        if len(vals) > 1:
            add("check", "set", "%s differs between sheets: %s" % (
                f, "; ".join("%r on %s" % (v, ", ".join(l[:4]) + ("..." if len(l) > 4 else ""))
                             for v, l in vals.items())))
    # page numbers inside each set
    for st in sets:
        pages = {}
        for s in st:
            lst = tb_by_layer.get(s["num"])
            if lst:
                p = lst[0][1].get("Page Number", "")
                if p:
                    pages.setdefault(p, []).append(s["num"])
        for p, l in pages.items():
            if len(l) > 1:
                add("fix", ", ".join(l), "Same page number %s on %d sheets" % (p, len(l)))
        nums = sorted(int(p) for p in pages if p.isdigit())
        if nums and nums != list(range(nums[0], nums[0] + len(nums))):
            add("check", st[0]["num"] + "...", "Page numbers in this set are not 1..n in a row: %s" % nums)
    if tbs:
        pd = {}
        prh = vs.GetObject(PRJ)
        if prh:
            for i in range(1, vs.NumFields(prh) + 1):
                f = vs.GetFldName(prh, i)
                pd[f] = vs.GetRField(tbs[0], PRJ, f) or ""
        for f, v in pd.items():
            if re.search(r"JOB|PERMIT|PROJECT NAME|ADDRESS", f, re.I) and (not v.strip() or PLACEHOLDER.search(v)):
                add("fix", "project", "Project data %s is blank or a placeholder: %r" % (f, v))

    # ---- sheet index worksheets: rows that start with a sheet number
    imgs = []
    vs.ForEachObject(lambda o: imgs.append(o), "(T=56)")
    indexed = {}
    for im in imgs:
        ws = vs.GetWSFromImage(im)
        name = vs.GetName(ws) or ""
        r, c = vs.GetWSRowColumnCount(ws)
        cells = [[vs.GetWSCellString(ws, i, j) for j in range(1, min(c, 4) + 1)] for i in range(1, min(r, 200) + 1)]
        txt = " ".join(" ".join(row) for row in cells[:3]).upper()
        if "INDEX" not in name.upper() and "INDEX" not in txt and "DRAWING LIST" not in txt:
            continue
        ln = vs.GetLName(vs.GetLayer(im))
        for row in cells:
            if row and SHEET_NO.fullmatch(row[0].strip() or "-"):
                indexed[_norm_no(row[0])] = (row[1] if len(row) > 1 else "", name or "index", ln)
    if imgs and indexed:
        for s in sheets:
            k = _norm_no(s["num"])
            if k not in indexed:
                add("fix", s["num"], "Sheet is not in the sheet index")
            elif _norm_title(indexed[k][0]) != _norm_title(s["title"]):
                add("check", s["num"], "Index title %r differs from the sheet title %r" % (indexed[k][0], s["title"]))
        for k, (t, nm, ln) in indexed.items():
            if k not in have:
                add("fix", ln, "Index lists %s (%s), but there is no such sheet" % (k, t))

    # ---- text: references to sheets, code editions
    codes = {}

    def ct(o):
        s = vs.GetText(o) or ""
        ln = vs.GetLName(vs.GetLayer(o))
        for m in SHEET_NO.finditer(s):
            k = _norm_no(m.group(1))
            if k in have:
                continue
            before = s[max(0, m.start() - 90):m.start()]
            ctx = (before[-50:] + m.group(1) + s[m.end():m.end() + 30]).replace("\r", " | ")
            if OTHER_JOB.search(before):
                add("info", ln, "Refers to %s of another job/drawing set: ...%s..." % (m.group(1), ctx.strip()), _center(vs, o))
            else:
                add("check", ln, "Refers to sheet %s, which is not in this set: ...%s..." % (m.group(1), ctx.strip()),
                    _center(vs, o))
        for m in CODE.finditer(s):
            yr = m.group(1) or m.group(3)
            nm = _norm_title(m.group(2) or m.group(4))
            nm = {"NYCECC": "ENERGY CONSERVATION CODE", "NYCBC": "BUILDING CODE", "NYCPC": "PLUMBING CODE",
                  "NYCFGC": "FUEL GAS CODE", "NYCMC": "MECHANICAL CODE"}.get(nm, nm)
            nm = re.sub(r"^(NEW YORK CITY|NYC)\s+", "", nm)
            codes.setdefault(nm, {}).setdefault(yr, set()).add(ln)
    vs.ForEachObject(ct, "(T=TEXT)")
    for nm, yrs in sorted(codes.items()):
        desc = "; ".join("%s on %s" % (y, ", ".join(sorted(l))) for y, l in sorted(yrs.items()))
        if len(yrs) > 1:
            add("check", "set", "%s cited with different years: %s" % (nm.title(), desc))
        else:
            add("info", "set", "%s cited: %s" % (nm.title(), desc))
        if energy_code_year and "ENERGY" in nm:
            for y, l in yrs.items():
                if y != str(energy_code_year):
                    add("fix", ", ".join(sorted(l)), "Energy code %s cited; current edition is %s" % (y, energy_code_year))

    # ---- drawing labels
    labs = {}

    def cl(o):
        try:
            ln = vs.GetLName(vs.GetLayer(o))
            no = vs.GetRField(o, "Drawing Label2", "Drawing")
            sh = vs.GetRField(o, "Drawing Label2", "Sheet")
            ti = vs.GetRField(o, "Drawing Label2", "Title")
        except Exception:
            return
        labs.setdefault((ln, no), []).append(o)
        if sh and ln in [x["num"] for x in sheets] and _norm_no(sh) != _norm_no(ln):
            add("fix", ln, "Drawing label %s says sheet %r" % (no, sh), _center(vs, o))
        if not ti.strip():
            add("fix", ln, "Drawing label %s has no title" % no, _center(vs, o))
        elif re.match(r"^[&,/\-]", ti.strip()) or ti.strip().endswith(("&", ",", "/")):
            add("check", ln, "Drawing label %s title looks cut off: %r" % (no, ti), _center(vs, o))
    vs.ForEachObject(cl, "(PON='Drawing Label2')")
    for (ln, no), l in labs.items():
        if len(l) > 1 and no:
            add("fix", ln, "Drawing number %s used %d times on this sheet" % (no, len(l)))

    # the same message on many sheets -> one finding listing the sheets
    grouped, seen = [], {}
    for e in F:
        k = (e["sev"], e["msg"])
        if k in seen:
            g = seen[k]
            g["sheet"] += ", " + e["sheet"]
            g["count"] = g.get("count", 1) + 1
        else:
            g = dict(e)
            seen[k] = g
            grouped.append(g)
    for g in grouped:
        if g.get("count", 1) > 3:
            g["sheet"] = "%d sheets: %s" % (g["count"], g["sheet"])
            g.pop("at", None)
    F = grouped
    order = {"fix": 0, "check": 1, "info": 2}
    F.sort(key=lambda e: (order[e["sev"]], e["sheet"]))
    summary = {k: sum(1 for e in F if e["sev"] == k) for k in order}
    return {"file": vs.GetFName(), "sheets": len(sheets), "sets": [[s["num"] for s in st] for st in sets],
            "title_blocks": len(tbs), "index_rows": len(indexed), "summary": summary, "findings": F}
