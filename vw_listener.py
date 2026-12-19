"""
vectorworks-mcp-connector - listener  (runs INSIDE Vectorworks 2026)  -  v2.13.0
=====================================================================

Starts a small socket server on 127.0.0.1 that lets the Claude MCP server
(vw_mcp_server.py) run Python code inside Vectorworks with full access to `vs`.

How it works
------------
Vectorworks only allows `vs.*` calls from the main thread, so this script runs a
blocking loop on the main thread while "listening". Vectorworks is busy until
the listener stops. It stops when:
  * you click Cancel in the "Claude MCP listener" box,
  * Claude sends the stop command (the vw_stop_listener tool was removed in 2.13),
  * nothing has been received for IDLE_TIMEOUT_MIN minutes, or
  * the file ~/.vw_mcp_stop exists (`touch ~/.vw_mcp_stop` in Terminal).

New in 2.13.0
  - inspect_object(h): type, class, layer, name, size, symbol, text, plug-in name and
    every record field of one object (used by the vw_inspect_object tool).

New in 2.7.0
  - draw_trace: a "poly" with "holes" is drawn as one shape with the holes cut out
    (wall shapes from the PDF import, e.g. a core wall around elevator shafts).

New in 2.6.0
------------
  * draw_trace(): objects with no layer ("L" empty) go on the active layer;
    create_classes=True creates classes the file lacks (used by public class profiles).

New in 2.5.0
------------
  * zoom_to() sized from a measured calibration of the drawing area (zoom_calibration.json)
    instead of whole-screen size x a guessed ppi, which zoomed ~1.5x too far in.
    calibrate_zoom(visible_w_in, visible_h_in) re-measures after a layout change.
  * If the active file changed since Claude's last command, every result says so and
    zoom_to() refuses once (force=True to override), so Claude can't move the view of a
    file the user switched to.

New in 2.4.0
------------
  * diff() on big files: above DIFF_BIG objects (default 20,000) Claude's commands are no
    longer fingerprinted before/after (that cost ~10 s per command on a 537k-object file).
    diff() then reports Claude's own changes too, and says how many commands ran.
    diff(layer) fingerprints only that layer - fast in any file.

New in 2.1.0
------------
  * diff(): what changed in the drawing since the last snapshot - added, deleted,
    moved, resized, re-classed, moved to another layer, pen restyled, text edited.
    Changes made by Claude's own commands are folded into the snapshot as they
    happen, so diff() shows only the user's edits. Snapshots are kept per file in
    ~/Documents/VectorworksMCP/snapshots/ (object UUIDs survive save/reopen).

New in 2.0.0
------------
  * Direct mode: the MCP server sends each command to Vectorworks with the
    AppleScript command "run Python script", which imports this file and calls
    _direct(). No listener loop, so Vectorworks stays usable between commands.
    The listener loop below (serve) still works as a fallback.

New in 1.3.0
------------
  * zoom_to(x0, y0, x1, y1) and zoom_layer(layer) helpers: pan + zoom the view to an area.

New in 1.2.0
------------
  * Helpers preloaded in every run_python call (see HELPERS below):
    draw_in, by_class, find_in_box, list_objects, class_check, draw_trace.
  * The user's active layer and class are restored after every call.
  * Code that uses API calls known to crash Vectorworks is refused (BLOCKED).
  * Every command is logged to ~/Documents/VectorworksMCP/logs/vw_mcp_log.jsonl.
  * The status box shows the last command and the idle time left.

Protocol: one JSON object per line in each direction.
  -> {"cmd": "ping"}
  -> {"cmd": "run_python", "code": "...", "redraw": true, "keep_context": false}
  -> {"cmd": "stop"}
  <- {"ok": true/false, "stdout": "...", "result": ..., "error": "..."}
"""

import contextlib
import io
import json
import math
import os
import re
import socket
import time
import traceback

import vs

HOST = "127.0.0.1"
PORT = int(os.environ.get("VW_MCP_PORT", "7400"))
IDLE_TIMEOUT_MIN = 30
STOP_FILE = os.path.expanduser("~/.vw_mcp_stop")
LOCK_FILE = os.path.expanduser("~/.vw_mcp_listening")  # exists while serve() runs
HOME_DIR = os.path.expanduser("~/Documents/VectorworksMCP")
LOG_FILE = os.path.join(HOME_DIR, "logs", "vw_mcp_log.jsonl")
MAX_MSG_BYTES = 20 * 1024 * 1024
LISTENER_VERSION = "2.13.0"
# Files above this many objects skip the automatic before/after fingerprint around each
# Claude command (at ~7 us/object it would add seconds per command on big files).
DIFF_BIG = int(os.environ.get("VW_MCP_DIFF_BIG", "20000"))
SNAP_DIR = os.path.join(HOME_DIR, "snapshots")

# API calls that crashed Vectorworks through the listener (2026-11-15 tests).
BLOCKED = {
    "GetVPLayerVisibility": "crashed Vectorworks twice; check viewport layer visibility by hand",
    "UndoOff": "clears the user's whole undo history; never call it",
}

# API calls that work but have known traps: the code runs, and the advice is added to the
# output (2.9 safe helpers).
WARN = {
    "ArcByCenter": "on sheet layers it ignores the user origin - use arc_bbox(cx, cy, r, start, sweep)",
    "SymbolToGroup": "on duplicated data tags it leaves junk groups behind - check the result",
    "CreateText": "text keeps the default font/size unless forced per character - text(x, y, s, ...) does it",
}

# persists between run_python calls (listener session, or Vectorworks session in
# direct mode). Kept across importlib.reload so a code update doesn't wipe it.
_state = globals().get("_state", {})


# --------------------------------------------------------------------------
# helpers available inside run_python
# --------------------------------------------------------------------------
_BYCLASS = ("SetPenColorByClass", "SetFillColorByClass", "SetFPatByClass",
            "SetLSByClass", "SetLWByClass", "SetOpacityByClass")


def by_class(h):
    """Make object h take pen, fill, line type, weight and opacity from its class."""
    for f in _BYCLASS:
        if hasattr(vs, f):
            getattr(vs, f)(h)
    return h


def draw_in(cls, layer, make):
    """Draw with `make()` on `layer` in class `cls`; attributes by class. Returns handle."""
    if not vs.GetObject(cls):
        raise ValueError("class not in file: %s" % cls)
    if not vs.GetLayerByName(layer):
        raise ValueError("layer not in file: %s" % layer)
    vs.Layer(layer)
    vs.NameClass(cls)
    h = make()
    if h is None:
        h = vs.LNewObj()
    vs.SetClass(h, cls)
    if vs.GetTypeN(h) != 10:
        by_class(h)
    return h


def text(x, y, s, cls=None, layer=None, size=None, font=None, just=1, valign=1):
    """Safe text: font, size, justification and vertical alignment set and then forced on
    every character (CreateText alone keeps defaults). just 1/2/3 = left/centre/right,
    valign 1 = top ... 5 = bottom. font = font name or index. Returns the handle."""
    if layer:
        vs.Layer(layer)
    if cls:
        if not vs.GetObject(cls):
            raise ValueError("class not in file: %s" % cls)
        vs.NameClass(cls)
    fid = None
    if font is not None:
        fid = font if isinstance(font, int) else vs.GetFontID(font)
        vs.TextFont(fid)
    if size:
        vs.TextSize(size)
    vs.TextJust(just)
    vs.TextVerticalAlign(valign)
    vs.TextOrigin(x, y)
    vs.CreateText(s)
    h = vs.LNewObj()
    n = len(s)
    if fid is not None:
        vs.SetTextFont(h, 0, n, fid)
    if size:
        vs.SetTextSize(h, 0, n, size)
    vs.SetTextJust(h, just)
    vs.SetTextVerticalAlign(h, valign)
    if cls:
        vs.SetClass(h, cls)
    return h


def arc_bbox(cx, cy, r, start, sweep, cls=None, layer=None):
    """Arc by centre that also works on sheet layers (ArcByCenter ignores the user origin
    there): drawn with vs.Arc on its bounding box. Angles in degrees, counter-clockwise."""
    if layer:
        vs.Layer(layer)
    if cls:
        if not vs.GetObject(cls):
            raise ValueError("class not in file: %s" % cls)
        vs.NameClass(cls)
    vs.Arc(cx - r, cy + r, cx + r, cy - r, start, sweep)
    h = vs.LNewObj()
    if cls:
        vs.SetClass(h, cls)
        by_class(h)
    return h


def _crit(layer=None, extra=None):
    parts = []
    if layer:
        parts.append("(L='%s')" % layer.replace("'", "''"))
    if extra:
        parts.append("(%s)" % extra)
    return "(" + " & ".join(parts) + ")" if parts else "ALL"


def _bbox(h):
    (a, b), (c, d) = vs.GetBBox(h)
    return [min(a, c), min(b, d), max(a, c), max(b, d)]


def find_in_box(x0, y0, x1, y1, layer=None, tol=0.0, inside=True):
    """Handles whose bbox is inside (or touches, inside=False) the box, in document units."""
    lo_x, hi_x = min(x0, x1) - tol, max(x0, x1) + tol
    lo_y, hi_y = min(y0, y1) - tol, max(y0, y1) + tol
    out = []

    def cb(h):
        a, b, c, d = _bbox(h)
        if inside:
            ok = a >= lo_x and c <= hi_x and b >= lo_y and d <= hi_y
        else:
            ok = not (c < lo_x or a > hi_x or d < lo_y or b > hi_y)
        if ok:
            out.append(h)
    vs.ForEachObject(cb, _crit(layer))
    return out


_TYPES = {2: "line", 3: "rect", 4: "oval", 5: "polygon", 6: "arc", 10: "text",
          11: "group", 15: "symbol", 21: "polyline", 56: "worksheet", 68: "wall", 86: "plug-in",
          122: "viewport"}


def list_objects(layer=None):
    """{class: {total, types}} for a layer (or the whole file)."""
    res = {}

    def cb(h):
        c = vs.GetClass(h)
        t = _TYPES.get(vs.GetTypeN(h), str(vs.GetTypeN(h)))
        r = res.setdefault(c, {"total": 0, "types": {}})
        r["total"] += 1
        r["types"][t] = r["types"].get(t, 0) + 1
    vs.ForEachObject(cb, _crit(layer))
    return dict(sorted(res.items()))


def class_check(layer=None):
    """Objects whose pen weight or line type differs from their class (text and plug-ins skipped)."""
    bad, n = [], [0]

    def cb(h):
        t = vs.GetTypeN(h)
        if t in (10, 86, 122, 56):
            return
        n[0] += 1
        c = vs.GetClass(h)
        lw, clw = vs.GetLW(h), vs.GetClLW(c)
        ls, cls_ = vs.GetLSN(h), vs.GetClLSN(c)
        if lw != clw or ls != cls_:
            bad.append({"class": c, "type": _TYPES.get(t, t), "lw": lw, "class_lw": clw,
                        "ls": ls, "class_ls": cls_, "bbox": [round(v, 2) for v in _bbox(h)]})
    vs.ForEachObject(cb, _crit(layer))
    return {"checked": n[0], "mismatches": len(bad), "examples": bad[:20]}


def inspect_object(h, max_value=200):
    """Everything readable about one object: type, class, layer, name, bbox, symbol, text,
    plug-in name, and every attached record with every field name and value (2.13)."""
    t = vs.GetTypeN(h)
    info = {"type": _TYPES.get(t, str(t)), "type_n": t, "class": vs.GetClass(h)}
    for key, fn in (("layer", lambda: vs.GetLName(vs.GetLayer(h))),
                    ("name", lambda: vs.GetName(h)),
                    ("bbox", lambda: [round(v, 3) for v in _bbox(h)])):
        try:
            v = fn()
            if v not in (None, "") and not (key == "name" and v == "none"):
                info[key] = v
        except Exception:
            pass
    if t == 15:
        try:
            info["symbol"] = vs.GetSymName(h)
        except Exception:
            pass
    if t == 10:
        try:
            info["text"] = vs.GetText(h)[:max_value]
        except Exception:
            pass
    if t == 68:
        try:
            info["wall_style"] = vs.GetWallStyle(h) or "(unstyled)"
            info["wall_thickness"] = round(vs.GetWallThickness(h)[1], 4)
            info["wall_height"] = round(vs.GetWallHeight(h)[0], 4)
        except Exception:
            pass
    plug = None
    try:
        pr = vs.GetParametricRecord(h)
        if pr:
            plug = vs.GetName(pr)
            info["plugin"] = plug
    except Exception:
        pass
    recs = []
    try:
        nrec = vs.NumRecords(h)
    except Exception:
        nrec = 0
    for i in range(1, nrec + 1):
        try:
            rec = vs.GetRecord(h, i)
            rname = vs.GetName(rec)
        except Exception:
            continue
        rdef = None
        try:
            rdef = vs.GetObject(rname)
        except Exception:
            pass
        nf = 0
        for src in (rdef, rec):
            if not src:
                continue
            try:
                nf = vs.NumFields(src)
            except Exception:
                nf = 0
            if nf:
                break
        fields = {}
        for j in range(1, nf + 1):
            try:
                fld = vs.GetFldName(src, j)
            except Exception:
                continue
            try:
                val = vs.GetRField(h, rname, fld)
            except Exception as e:
                val = "<unreadable: %s>" % str(e)[:60]
            if isinstance(val, str) and len(val) > max_value:
                val = val[:max_value] + "..."
            fields[fld] = val
        recs.append({"record": rname, "plugin_record": rname == plug, "fields": fields})
    info["records"] = recs
    return info


def _make_prim(o):
    k = o["k"]
    if k == "wall":                                    # a real Vectorworks wall (2.12)
        (a, b), (c, d) = o["a"], o["b"]
        vs.Wall(a, b, c, d)
        h = vs.LNewObj()
        vs.SetWallThickness(h, float(o["t"]))
        if o.get("h"):
            try:
                vs.SetWallHeights(h, float(o["h"]), float(o["h"]))
            except Exception:
                pass
        return h
    if k == "line" and len(o["p"]) == 2:
        (a, b), (c, d) = o["p"]
        vs.MoveTo(a, b)
        vs.LineTo(c, d)
    elif k in ("line", "poly"):
        vs.ClosePoly() if k == "poly" else vs.OpenPoly()
        vs.BeginPoly()
        for x, y in o["p"]:
            vs.AddPoint(x, y)
        vs.EndPoly()
        if k == "poly" and o.get("holes"):           # a wall shape with openings inside it
            cur = vs.LNewObj()
            for hole in o["holes"]:
                vs.ClosePoly()
                vs.BeginPoly()
                for x, y in hole:
                    vs.AddPoint(x, y)
                vs.EndPoly()
                hh = vs.LNewObj()
                cut = vs.ClipSurfaceN(cur, hh)          # a polyline with the hole cut out
                vs.DelObject(hh)
                if cut and str(cut) != str(cur):        # never delete the result itself
                    vs.DelObject(cur)
                    cur = cut
            return cur
    elif k == "arc":
        x, y = o["ctr"]
        vs.ArcByCenter(x, y, o["r"], o["a0"], o["sw"])
    elif k == "circle":
        x, y = o["ctr"]
        r = o["r"]
        vs.Oval(x - r, y + r, x + r, y - r)
    elif k == "oval":
        x1, y1, x2, y2 = o["b"]
        vs.Oval(x1, y1, x2, y2)
    elif k == "rrect":
        x1, y1, x2, y2 = o["b"]
        vs.RRect(x1, y1, x2, y2, 8, 8)
    elif k == "text":
        x, y = o["p"]
        vs.TextOrigin(x, y)
        vs.CreateText(o["s"])
    else:
        raise ValueError("unknown kind " + k)
    return vs.LNewObj()


PREVIEW_PREFIX = "CLAUDE PREVIEW - "


def _preview_layer(target):
    """The preview layer for a target design layer: 'CLAUDE PREVIEW - <target>', made on first
    use with the target's scale, so text and line weights look the same after apply."""
    name = PREVIEW_PREFIX + target
    if not vs.GetLayerByName(name):
        th = vs.GetLayerByName(target)
        vs.Layer(name)                                  # creates the design layer
        if th:
            try:
                vs.SetLScale(vs.GetLayerByName(name), vs.GetLScale(th))
            except Exception:
                pass
    return name


def preview_status():
    """Preview layers in the open file: what is waiting to be applied, by target layer."""
    out = {}
    h = vs.FLayer()
    while h:
        ln = vs.GetLName(h)
        if ln.startswith(PREVIEW_PREFIX):
            by = {}
            o = vs.FInLayer(h)
            while o:
                c = vs.GetClass(o)
                by[c] = by.get(c, 0) + 1
                o = vs.NextObj(o)
            out[ln[len(PREVIEW_PREFIX):]] = {"objects": sum(by.values()), "by_class": by,
                                             "target_exists": bool(vs.GetLayerByName(ln[len(PREVIEW_PREFIX):]))}
        h = vs.NextLayer(h)
    return out


def _preview_layers(target=None):
    res = []
    h = vs.FLayer()
    while h:
        ln = vs.GetLName(h)
        if ln.startswith(PREVIEW_PREFIX) and (not target or ln == PREVIEW_PREFIX + target):
            res.append(h)
        h = vs.NextLayer(h)
    return res


def _drop_layer(h, fallback):
    """Delete an empty layer; Vectorworks will not delete the active layer, so step off it."""
    if vs.GetLName(vs.ActLayer()) == vs.GetLName(h):
        vs.Layer(fallback if vs.GetLayerByName(fallback) else vs.GetLName(vs.FLayer()))
    vs.DelObject(h)


def preview_apply(target=None):
    """Move everything on the preview layer(s) onto the real target layer(s), keeping classes,
    then remove the empty preview layers. target = one target layer name, or all."""
    done = {}
    for h in _preview_layers(target):
        tname = vs.GetLName(h)[len(PREVIEW_PREFIX):]
        th = vs.GetLayerByName(tname)
        if not th:
            done[tname] = {"error": "target layer no longer exists - nothing moved"}
            continue
        objs = []
        o = vs.FInLayer(h)
        while o:
            objs.append(o)
            o = vs.NextObj(o)
        for o in objs:
            vs.SetParent(o, th)
        left = vs.NumObj(h)
        if left == 0:
            _drop_layer(h, tname)
        done[tname] = {"moved": len(objs), "left_on_preview": left}
    return done


def preview_discard(target=None):
    """Delete everything on the preview layer(s) and the layers themselves."""
    done = {}
    for h in _preview_layers(target):
        tname = vs.GetLName(h)[len(PREVIEW_PREFIX):]
        objs = []
        o = vs.FInLayer(h)
        while o:
            objs.append(o)
            o = vs.NextObj(o)
        for o in objs:
            vs.DelObject(o)
        _drop_layer(h, tname)
        done[tname] = {"deleted": len(objs)}
    return done


def draw_trace(path, test=False, only=None, create_classes=False, preview=False):
    """Draw a trace JSON (list of {c, L, k, ...} in document units). test=True deletes afterwards.
    An empty L means the active layer. create_classes=True creates missing classes.
    preview=True (2.11) draws on 'CLAUDE PREVIEW - <layer>' instead; preview_apply() moves it
    onto the real layer after the user approves, preview_discard() removes it."""
    objs = json.load(open(os.path.expanduser(path), encoding="utf-8"))
    if only:
        objs = [o for o in objs if o["c"] in only]
    active = vs.GetLName(vs.ActLayer())
    for o in objs:
        o["L"] = o.get("L") or active
    missing_cls = sorted({o["c"] for o in objs if not vs.GetObject(o["c"])})
    missing_lay = sorted({o["L"] for o in objs if not vs.GetLayerByName(o["L"])})
    created = []
    if missing_cls and create_classes:
        for c in missing_cls:
            vs.NameClass(c)                    # creates the class
            created.append(c)
        missing_cls = []
    if missing_cls or missing_lay:
        return {"error": "missing classes/layers in this file", "missing": missing_cls + missing_lay}
    prev_layers = []
    if preview and not test:
        for t in sorted({o["L"] for o in objs}):
            prev_layers.append(_preview_layer(t))
        for o in objs:
            o["L"] = PREVIEW_PREFIX + o["L"]
    layers = sorted({o["L"] for o in objs})

    def _count():
        n = [0]
        for ln in layers:
            vs.ForEachObject(lambda h: n.__setitem__(0, n[0] + 1), "((L='%s'))" % ln.replace("'", ""))
        return n[0]
    before = _count()
    made, errs, handles = {}, [], []
    walls = {}                                  # wall id -> (handle, object) for joining
    for o in objs:
        try:
            vs.Layer(o["L"])
            vs.NameClass(o["c"])
            if o["k"] in ("line", "poly") and len(o.get("p", [])) >= 2:
                xs = [p[0] for p in o["p"]]
                ys = [p[1] for p in o["p"]]
                if max(xs) - min(xs) < 0.05 and max(ys) - min(ys) < 0.05:
                    errs.append([o.get("c"), o.get("k"), "skipped: zero size"])
                    continue
            last = str(vs.LNewObj())
            h = _make_prim(o)
            if h is None or str(h) == last:
                # Vectorworks made nothing (e.g. a zero-length line); LNewObj would still
                # point at the previous object, so never touch it (2.12)
                errs.append([o.get("c"), o.get("k"), "not created (zero size?)"])
                continue
            vs.SetClass(h, o["c"])
            if o["k"] not in ("text", "wall"):
                by_class(h)
            handles.append(h)
            made[o["c"]] = made.get(o["c"], 0) + 1
            if o["k"] == "wall" and "id" in o:
                walls[o["id"]] = (h, o)
        except Exception as e:
            errs.append([o.get("c"), o.get("k"), str(e)[:80]])
    joins = {"L_ok": 0, "T_ok": 0, "failed": 0}
    done_pairs = set()
    for wid, (h, o) in walls.items():           # join walls at corners (L) and T's
        for end, j, kind in o.get("joins", []):
            ptk = tuple(round(v) for v in (o["a"] if end == "a" else o["b"]))
            if j not in walls or (min(wid, j), max(wid, j), ptk) in done_pairs:
                continue
            h2, o2 = walls[j]
            pt = o["a"] if end == "a" else o["b"]
            oth = o["b"] if end == "a" else o["a"]
            L = math.hypot(oth[0] - pt[0], oth[1] - pt[1]) or 1.0
            step = min(2.0, L / 4)               # a point just inside this wall, by the joint
            p1 = (pt[0] + (oth[0] - pt[0]) / L * step, pt[1] + (oth[1] - pt[1]) / L * step)
            a2, b2 = o2["a"], o2["b"]
            L2 = math.hypot(b2[0] - a2[0], b2[1] - a2[1]) or 1.0
            u2 = ((b2[0] - a2[0]) / L2, (b2[1] - a2[1]) / L2)
            s2 = (pt[0] - a2[0]) * u2[0] + (pt[1] - a2[1]) * u2[1]
            s2 = min(max(s2, step), L2 - step) if kind == "L" else s2
            p2 = (a2[0] + u2[0] * s2, a2[1] + u2[1] * s2)
            try:
                ok = vs.JoinWalls(h, h2, p1[0], p1[1], p2[0], p2[1], 2 if kind == "L" else 1, False, False)
            except Exception:
                ok = False
            if ok:
                joins["L_ok" if kind == "L" else "T_ok"] += 1
            else:
                joins["failed"] += 1
                joins.setdefault("failed_list", []).append(
                    [wid, j, kind, [round(v, 1) for v in pt], [round(v, 1) for v in p1], [round(v, 1) for v in p2]])
            done_pairs.add((min(wid, j), max(wid, j), ptk))
    added = _count() - before                   # what actually arrived in the file
    ext = None
    for h in handles:                           # numbers to check against, not just a picture
        try:
            (x0, y0), (x1, y1) = vs.GetBBox(h)
            b = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            ext = b if ext is None else (min(ext[0], b[0]), min(ext[1], b[1]), max(ext[2], b[2]), max(ext[3], b[3]))
        except Exception:
            pass
    if test:
        for h in handles:
            vs.DelObject(h)
    res = {"drawn": sum(made.values()), "by_class": made, "errors": errs[:10],
           "objects_added_to_file": added, "test_mode_deleted": bool(test)}
    if added != sum(made.values()):
        res["warning"] = ("%d objects were made but %d arrived in the file - check the drawing"
                          % (sum(made.values()), added))
    if created:
        res["classes_created"] = created
    if walls:
        res["walls"] = {"made": len(walls), "joins": joins}
    if ext:
        res["extent"] = {"box": [round(v, 2) for v in ext],
                         "size_ft": [round((ext[2] - ext[0]) / 12, 2), round((ext[3] - ext[1]) / 12, 2)]}
    if prev_layers:
        res["preview_layers"] = prev_layers
        res["next"] = ("On preview only. Show the user; then vw_preview('apply') moves it onto the real "
                       "layer, vw_preview('discard') removes it.")
    return res


# Zoom calibration: how much drawing the view area shows. At zoom Z (%) on a layer of scale S
# the view shows K_w * S / Z document inches across and K_h * S / Z down. Measured on a
# 14" MacBook Pro, default palette layout (2026-11-17): 25% on 1/4" showed ~1424" x ~860".
# Re-measure on other screens with calibrate_zoom().
ZOOM_CAL_FILE = os.path.join(HOME_DIR, "zoom_calibration.json")
ZOOM_CAL_DEFAULT = {"K_w": 741.7, "K_h": 447.9, "measured": "2026-11-17 14in MacBook Pro"}


def _zoom_cal():
    try:
        with open(ZOOM_CAL_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return dict(ZOOM_CAL_DEFAULT)


def calibrate_zoom(visible_w_in, visible_h_in, zoom=None, scale=None):
    """Store a new calibration: the view showed visible_w_in x visible_h_in document inches
    (read off the rulers) at `zoom` % on a layer of `scale` (defaults: current)."""
    zoom = zoom or vs.GetZoom()
    scale = scale or vs.GetLScale(vs.ActLayer()) or 1.0
    cal = {"K_w": round(visible_w_in * zoom / scale, 1), "K_h": round(visible_h_in * zoom / scale, 1),
           "measured": time.strftime("%Y-%m-%d %H:%M")}
    with open(ZOOM_CAL_FILE, "w", encoding="utf-8") as f:
        json.dump(cal, f)
    return cal


def _file_guard(force):
    ch = _state.get("_file_changed")
    if ch and not force:
        _state.pop("_file_changed", None)
        raise RuntimeError("The active file changed from %r to %r since Claude's last command. "
                           "Not moving the view. Check with the user, then call again." % ch)


def zoom_to(x0, y0, x1, y1, fill=0.5, ppi=None, force=False):
    """Pan and zoom the view so the box (document units) fills about `fill` of the view."""
    _file_guard(force)
    cal = _zoom_cal()
    scale = vs.GetLScale(vs.ActLayer()) or 1.0
    bw, bh = max(abs(x1 - x0), 1e-6), max(abs(y1 - y0), 1e-6)
    z = min(cal["K_w"] * scale * fill / bw, cal["K_h"] * scale * fill / bh)
    z = max(1.0, min(z, 20000.0))
    vs.SetVCenter((x0 + x1) / 2.0, (y0 + y1) / 2.0)
    vs.SetZoom(z)
    vs.ReDrawAll()
    return {"zoom_pct": round(z, 1), "center": [round((x0 + x1) / 2.0, 2), round((y0 + y1) / 2.0, 2)],
            "box": [x0, y0, x1, y1], "layer_scale": scale,
            "view_shows_in": [round(cal["K_w"] * scale / z, 1), round(cal["K_h"] * scale / z, 1)],
            "file": vs.GetFName()}


def zoom_layer(layer, fill=0.6, ppi=None, force=False):
    """Zoom to everything on a layer."""
    boxes = []
    vs.ForEachObject(lambda h: boxes.append(_bbox(h)), _crit(layer))
    if not boxes:
        return {"error": "nothing on layer %s" % layer}
    x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
    x1 = max(b[2] for b in boxes); y1 = max(b[3] for b in boxes)
    return zoom_to(x0, y0, x1, y1, fill, ppi, force)


# --------------------------------------------------------------------------
# snapshots and diff: what the user changed since Claude last looked
# --------------------------------------------------------------------------
_F = ("layer", "class", "type", "x0", "y0", "x1", "y1", "lw", "ls", "text", "name")


def _fingerprint(layer=None):
    """{uuid: [layer, class, type, x0, y0, x1, y1, lw, ls, text, name]} for every object
    (or only those on `layer`)."""
    recs = {}

    def cb(h):
        try:
            u = vs.GetObjectUuid(h)
            t = vs.GetTypeN(h)
            a, b, c, d = _bbox(h)
            txt = ""
            if t == 10:
                try:
                    txt = (vs.GetText(h) or "")[:80]
                except Exception:
                    pass
            recs[u] = [vs.GetLName(vs.GetLayer(h)), vs.GetClass(h), t,
                       round(a, 3), round(b, 3), round(c, 3), round(d, 3),
                       vs.GetLW(h), vs.GetLSN(h), txt, vs.GetName(h) or ""]
        except Exception:
            pass
    vs.ForEachObject(cb, _crit(layer))
    return recs


def _snap_path():
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", vs.GetFPathName() or vs.GetFName() or "untitled")
    return os.path.join(SNAP_DIR, name[-120:] + ".json")


def _load_snap():
    """The current file's snapshot, from memory or disk; None if there is none."""
    path = _snap_path()
    snap = _state.get("_snap")
    if snap and snap.get("path") == path:
        return snap
    try:
        with open(path, encoding="utf-8") as f:
            snap = json.load(f)
        snap["path"] = path
        _state["_snap"] = snap
        return snap
    except Exception:
        return None


def _save_snap(objs, note):
    path = _snap_path()
    snap = {"path": path, "file": vs.GetFName(), "t": time.strftime("%Y-%m-%d %H:%M:%S"),
            "note": note, "objs": objs}
    _state["_snap"] = snap
    try:
        os.makedirs(SNAP_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snap, f)
        os.replace(tmp, path)
    except Exception:
        pass
    return snap


def snapshot():
    """Take a fresh baseline of the whole file (forgets pending changes)."""
    objs = _fingerprint()
    _save_snap(objs, "baseline")
    return {"baseline": len(objs), "file": vs.GetFName()}


def _fold_claude_changes(pre, post):
    """Apply what one Claude command changed (pre -> post) to the stored snapshot."""
    snap = _load_snap()
    if not snap:
        return
    objs = snap["objs"]
    n = 0
    for u, r in post.items():
        if pre.get(u) != r:
            objs[u] = r
            n += 1
    for u in pre:
        if u not in post and u in objs:
            del objs[u]
            n += 1
    if n:
        _save_snap(objs, "after Claude command")


def _describe(old, new):
    o, n = dict(zip(_F, old)), dict(zip(_F, new))
    kinds, detail = [], []
    w0, h0 = o["x1"] - o["x0"], o["y1"] - o["y0"]
    w1, h1 = n["x1"] - n["x0"], n["y1"] - n["y0"]
    tol = 1e-3
    if abs(w0 - w1) > tol or abs(h0 - h1) > tol:
        kinds.append("resized")
        detail.append("size %.2f x %.2f -> %.2f x %.2f" % (w0, h0, w1, h1))
    elif abs(o["x0"] - n["x0"]) > tol or abs(o["y0"] - n["y0"]) > tol:
        kinds.append("moved")
        detail.append("moved by (%.2f, %.2f)" % (n["x0"] - o["x0"], n["y0"] - o["y0"]))
    for k, label in (("class", "reclassed"), ("layer", "relayered"), ("text", "text edited"),
                     ("name", "renamed")):
        if o[k] != n[k]:
            kinds.append(label)
            detail.append("%s: %r -> %r" % (k, o[k], n[k]))
    if o["lw"] != n["lw"] or o["ls"] != n["ls"]:
        kinds.append("pen restyled")
        detail.append("lw %s -> %s, ls %s -> %s" % (o["lw"], n["lw"], o["ls"], n["ls"]))
    if o["type"] != n["type"]:
        kinds.append("converted")
        detail.append("type %s -> %s" % (_TYPES.get(o["type"], o["type"]),
                                          _TYPES.get(n["type"], n["type"])))
    return kinds or ["changed"], "; ".join(detail)


def diff(layer=None, update=True, limit=40):
    """What changed since the last snapshot (the user's edits only). update=True makes now the
    new baseline. First call on a file just takes the baseline."""
    snap = _load_snap()
    cur = _fingerprint(layer)
    if not snap:
        if layer:
            cur = _fingerprint()
        _save_snap(cur, "baseline")
        return {"baseline_taken": len(cur), "file": vs.GetFName(),
                "note": "No earlier snapshot for this file; changes are tracked from now."}
    old = snap["objs"]
    if layer:                                      # compare only that layer
        old = {u: r for u, r in old.items() if r[0] == layer}

    def keep(r):
        return not layer or r[0] == layer

    def short(u, r, kind, detail=""):
        d = dict(zip(_F, r))
        e = {"change": kind, "type": _TYPES.get(d["type"], d["type"]), "class": d["class"],
             "layer": d["layer"], "bbox": [d["x0"], d["y0"], d["x1"], d["y1"]], "id": u[:8]}
        if d["text"]:
            e["text"] = d["text"][:40]
        if detail:
            e["detail"] = detail
        return e

    items, counts, by_class, by_layer = [], {}, {}, {}

    def add(e, kinds):
        items.append(e)
        for k in kinds:
            counts[k] = counts.get(k, 0) + 1
        by_class[e["class"]] = by_class.get(e["class"], 0) + 1
        by_layer[e["layer"]] = by_layer.get(e["layer"], 0) + 1

    for u, r in cur.items():
        if u not in old:
            if layer and u in snap["objs"]:        # moved here from another layer
                kinds, detail = _describe(snap["objs"][u], r)
                add(short(u, r, ", ".join(kinds), detail), kinds)
            elif keep(r):
                add(short(u, r, "added"), ["added"])
        elif old[u] != r and (keep(r) or keep(old[u])):
            kinds, detail = _describe(old[u], r)
            add(short(u, r, ", ".join(kinds), detail), kinds)
    for u, r in old.items():
        if u not in cur and keep(r):
            add(short(u, r, "deleted"), ["deleted"])
    n_claude = _state.pop("_claude_cmds", 0) if update else _state.get("_claude_cmds", 0)
    big = len(snap["objs"]) > DIFF_BIG
    res = {"file": vs.GetFName(), "since": snap.get("t"), "layer": layer or "all",
           "objects_now": len(cur), "changed_objects": len(items), "counts": counts,
           "by_class": dict(sorted(by_class.items(), key=lambda kv: -kv[1])[:15]),
           "by_layer": dict(sorted(by_layer.items(), key=lambda kv: -kv[1])[:15]),
           "items": items[:limit], "more": max(0, len(items) - limit)}
    if big:
        res["large_file"] = ("%d objects: Claude's own changes are not separated out." %
                             len(snap["objs"]))
        res["claude_commands_since"] = n_claude
    if update:
        if layer:                                  # refresh only that layer's entries
            objs = {u: r for u, r in snap["objs"].items() if r[0] != layer}
            objs.update(cur)
            _save_snap(objs, "after diff (%s)" % layer)
        else:
            _save_snap(cur, "after diff")
    return res


HELPERS = {"calibrate_zoom": calibrate_zoom, "diff": diff, "snapshot": snapshot, "zoom_to": zoom_to, "zoom_layer": zoom_layer, "by_class": by_class, "draw_in": draw_in, "find_in_box": find_in_box,
           "list_objects": list_objects, "class_check": class_check, "draw_trace": draw_trace}


# --------------------------------------------------------------------------
# listener plumbing
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# run IDs (2.9): every object a writing command adds is stamped with a hidden record
# "Claude Run" (run id, tool, time), so one run can be listed or removed later, even after
# the user has edited around it, without relying on Cmd-Z.
# --------------------------------------------------------------------------
RUN_REC = "Claude Run"


def _layer_counts():
    out = {}
    h = vs.FLayer()
    while h:
        out[vs.GetLName(h)] = vs.NumObj(h)
        h = vs.NextLayer(h)
    return out


def _ensure_run_record():
    if not vs.GetObject(RUN_REC):
        vs.NewField(RUN_REC, "run", "", 4, 0)
        vs.NewField(RUN_REC, "tool", "", 4, 0)
        vs.NewField(RUN_REC, "time", "", 4, 0)


def _tag_new(pre, run_id, tool):
    """Stamp the objects added since `pre` (layer -> object count). New objects are added
    at the end of their layer's list. Returns how many were stamped."""
    post = _layer_counts()
    todo = [(ln, pre.get(ln, 0), n) for ln, n in post.items() if n > pre.get(ln, 0)]
    if not todo:
        return 0
    _ensure_run_record()
    stamp = time.strftime("%Y-%m-%d %H:%M")
    n_tag = 0
    for ln, before, after in todo:
        h = vs.FInLayer(vs.GetLayerByName(ln))
        i = 0
        while h and i < before:
            h = vs.NextObj(h)
            i += 1
        while h:
            try:
                if vs.GetRField(h, RUN_REC, "run"):    # already stamped (e.g. moved by preview apply)
                    h = vs.NextObj(h)
                    continue
                vs.SetRecord(h, RUN_REC)
                vs.SetRField(h, RUN_REC, "run", run_id)
                vs.SetRField(h, RUN_REC, "tool", tool)
                vs.SetRField(h, RUN_REC, "time", stamp)
                n_tag += 1
            except Exception:
                pass
            h = vs.NextObj(h)
    return n_tag


def runs(limit=20):
    """Claude's runs still present in this file: {run: {tool, time, objects, layers}}, newest first."""
    if not vs.GetObject(RUN_REC):
        return {}
    found = {}

    def cb(h):
        r = vs.GetRField(h, RUN_REC, "run")
        e = found.setdefault(r, {"tool": vs.GetRField(h, RUN_REC, "tool"),
                                 "time": vs.GetRField(h, RUN_REC, "time"), "objects": 0, "layers": set()})
        e["objects"] += 1
        e["layers"].add(vs.GetLName(vs.GetLayer(h)))
    vs.ForEachObject(cb, "(R IN ['%s'])" % RUN_REC)
    order = sorted(found, key=lambda r: (found[r]["time"], r), reverse=True)[:limit]
    return {r: dict(found[r], layers=sorted(found[r]["layers"])) for r in order}


def revert_run(run_id):
    """Delete every object stamped with this run id. Returns what was removed."""
    if not vs.GetObject(RUN_REC):
        return {"removed": 0, "note": "no Claude runs in this file"}
    hs = []
    vs.ForEachObject(lambda h: hs.append(h), "(('%s'.'run'='%s'))" % (RUN_REC, run_id.replace("'", "")))
    by = {}
    for h in hs:
        k = vs.GetLName(vs.GetLayer(h)) + " / " + vs.GetClass(h)
        by[k] = by.get(k, 0) + 1
    for h in hs:
        vs.DelObject(h)
    return {"removed": len(hs), "by_layer_class": by, "run": run_id, "file": vs.GetFName()}


HELPERS.update(runs=runs, revert_run=revert_run, text=text, arc_bbox=arc_bbox, inspect_object=inspect_object,
               preview_status=preview_status, preview_apply=preview_apply, preview_discard=preview_discard)


def _jsonable(value):
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return repr(value)


def _blocked(code):
    hits = [name for name in BLOCKED if re.search(r"\b%s\b" % name, code)]
    if not hits:
        return None
    return "Refused: this code uses %s (%s). Nothing was run." % (
        ", ".join(hits), "; ".join(BLOCKED[h] for h in hits))


def _context():
    try:
        return vs.GetLName(vs.ActLayer()), vs.ActiveClass()
    except Exception:
        return None, None


def _restore(ctx):
    layer, cls = ctx
    try:
        if layer and vs.GetLName(vs.ActLayer()) != layer:
            vs.Layer(layer)
        if cls and vs.ActiveClass() != cls:
            vs.NameClass(cls)
    except Exception:
        pass


def _run_python(code, redraw=True, keep_context=False, expect_file=None, guard=False, tool="run_python"):
    msg = _blocked(code)
    if msg:
        return {"ok": False, "error": msg, "stdout": ""}
    ns = {"vs": vs, "state": _state, "result": None, "__name__": "__vw_mcp__"}
    ns.update(HELPERS)
    cur_file = _doc_name()
    prev_file = _state.get("_last_file")
    # hard file guard (2.9): a command that can change the drawing is refused when the open
    # file is not the one named, or when the user switched files since Claude's last command
    # and the call does not name the file. Nothing runs; _last_file stays, so it keeps refusing.
    if expect_file and cur_file != expect_file:
        return {"ok": False, "stdout": "", "error":
                "REFUSED: the open file is %r, not %r. Nothing was done." % (cur_file, expect_file)}
    if guard and not expect_file and prev_file and cur_file != prev_file:
        return {"ok": False, "stdout": "", "error":
                "REFUSED: the active file changed from %r to %r since Claude's last command. "
                "Nothing was done. Check with the user which file to work in, then call again "
                "with file=%r." % (prev_file, cur_file, cur_file)}
    ctx = _context()
    _state["_last_file"] = cur_file
    run_id = pre_counts = None
    if guard:
        run_id = time.strftime("%m%d-%H%M%S")
        try:
            pre_counts = _layer_counts()
            vs.NameUndoEvent("Claude %s %s" % (tool, run_id))
        except Exception:
            pre_counts = None
    if prev_file and cur_file != prev_file:
        _state["_file_changed"] = (prev_file, cur_file)
    else:
        _state.pop("_file_changed", None)
    pre = None
    snap = None if re.search(r"\b(diff|snapshot)\(", code) else _load_snap()
    if snap is not None:
        if len(snap["objs"]) <= DIFF_BIG:
            try:
                pre = _fingerprint()
            except Exception:
                pre = None
        else:                                      # big file: just count Claude's commands
            _state["_claude_cmds"] = _state.get("_claude_cmds", 0) + 1
    out = io.StringIO()
    resp = {"ok": True}
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            exec(compile(code, "<claude>", "exec"), ns)
        resp["result"] = _jsonable(ns.get("result"))
    except Exception:
        resp["ok"] = False
        resp["error"] = traceback.format_exc()
    finally:
        if not keep_context:
            _restore(ctx)
    if pre_counts is not None:
        try:
            n = _tag_new(pre_counts, run_id, tool)
            if n:
                resp["run"] = {"id": run_id, "objects_stamped": n,
                               "note": "remove this run with vw_runs(revert=%r)" % run_id}
        except Exception as e:
            resp["run"] = {"id": run_id, "error": str(e)[:120]}
    resp["stdout"] = out.getvalue()
    tips = [n for n in WARN if re.search(r"\bvs\.%s\b" % n, code)]
    if tips:
        resp["stdout"] = "".join("TIP: %s - %s\n" % (n, WARN[n]) for n in tips) + resp["stdout"]
    if prev_file and cur_file != prev_file:
        resp["stdout"] = ("NOTE: the active file is now %r (it was %r at Claude's last "
                          "command).\n" % (cur_file, prev_file)) + resp["stdout"]
    if pre is not None:
        try:
            _fold_claude_changes(pre, _fingerprint())
        except Exception:
            pass
    if redraw:
        try:
            vs.ReDrawAll()
        except Exception:
            pass
    return resp


def _doc_name():
    try:
        return vs.GetFName()
    except Exception:
        return None


def _handle(msg):
    cmd = msg.get("cmd")
    if cmd == "ping":
        return {"ok": True, "result": {"listener": LISTENER_VERSION,
                                       "vw_version": _jsonable(_vw_version()),
                                       "document": _doc_name(),
                                       "helpers": sorted(HELPERS),
                                       "idle_timeout_min": IDLE_TIMEOUT_MIN}}, False
    if cmd == "run_python":
        return _run_python(msg.get("code", ""), msg.get("redraw", True),
                           msg.get("keep_context", False), msg.get("file") or None,
                           bool(msg.get("guard")), msg.get("tool") or "run_python"), False
    if cmd == "stop":
        return {"ok": True, "result": "listener stopping"}, True
    return {"ok": False, "error": "unknown cmd: %r" % cmd}, False


def _vw_version():
    try:
        return vs.GetVersion()
    except Exception:
        return None


def _log(entry):
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def _recv_line(conn):
    buf = b""
    conn.settimeout(30)
    while b"\n" not in buf:
        chunk = conn.recv(65536)
        if not chunk:
            break
        buf += chunk
        if len(buf) > MAX_MSG_BYTES:
            raise ValueError("message too large")
    return buf.split(b"\n", 1)[0]


class _CancelBox:
    """Progress dialog with a Cancel button so the user can stop the listener.

    Every vs.ProgressDlg* call is guarded: if anything fails, the box is
    disabled and the listener keeps working the old way (stop file / idle).
    """

    def __init__(self):
        self.on = False
        self._last_text = ""
        try:
            vs.ProgressDlgOpen("Claude MCP listener %s" % LISTENER_VERSION, True)
            vs.ProgressDlgSetMeter("Vectorworks is busy while Claude works. "
                                   "Click Cancel to stop the listener.")
            vs.ProgressDlgStart(100.0, 1000000)
            self.on = True
        except Exception:
            self.close()

    def status(self, text):
        if self.on and text != self._last_text:
            try:
                vs.ProgressDlgSetMeter(text + "  -  Click Cancel to stop.")
                self._last_text = text
            except Exception:
                self.on = False

    def cancelled(self):
        """Let Vectorworks process the Cancel click, then report it."""
        if not self.on:
            return False
        try:
            vs.ProgressDlgYield(1)
            return bool(vs.ProgressDlgHasCancel())
        except Exception:
            self.on = False
            return False

    def close(self):
        for fn in ("ProgressDlgEnd", "ProgressDlgClose"):
            try:
                getattr(vs, fn)()
            except Exception:
                pass
        self.on = False


def serve():
    if os.path.exists(STOP_FILE):
        os.remove(STOP_FILE)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind((HOST, PORT))
    except OSError as e:
        vs.AlrtDialog("MCP listener could not start on port %d:\n%s\n\n"
                      "Is another listener already running?" % (PORT, e))
        return
    srv.listen(1)
    srv.settimeout(0.5)
    try:
        with open(LOCK_FILE, "w") as f:
            f.write(str(PORT))
    except Exception:
        pass
    vs.Message("Claude MCP listener %s running on %s:%d - Vectorworks is busy while "
               "Claude works. Stops after %d idle min." % (LISTENER_VERSION, HOST, PORT,
                                                           IDLE_TIMEOUT_MIN))
    box = _CancelBox()
    _log({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "event": "start",
          "version": LISTENER_VERSION, "document": _doc_name()})
    last = time.time()
    last_cmd = "none yet"
    stop = False
    reason = "stopped"
    try:
        while not stop:
            if box.cancelled():
                reason = "cancel button"
                break
            if os.path.exists(STOP_FILE):
                reason = "stop file"
                break
            idle = time.time() - last
            if idle > IDLE_TIMEOUT_MIN * 60:
                reason = "idle timeout"
                break
            left = int((IDLE_TIMEOUT_MIN * 60 - idle) // 60) + 1
            box.status("Listening. Last: %s. Auto-stop in %d min" % (last_cmd, left))
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            last = time.time()
            with conn:
                t0 = time.time()
                msg = {}
                try:
                    line = _recv_line(conn)
                    msg = json.loads(line.decode("utf-8"))
                    box.status("Running Claude command (%s)" % msg.get("cmd"))
                    resp, stop = _handle(msg)
                except Exception:
                    resp = {"ok": False, "error": traceback.format_exc()}
                try:
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
                except OSError:
                    pass
                last_cmd = "%s at %s" % (msg.get("cmd", "?"), time.strftime("%H:%M"))
                _log({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "cmd": msg.get("cmd"), "tool": msg.get("tool"),
                      "code": (msg.get("code") or "")[:4000],
                      "ok": resp.get("ok"), "secs": round(time.time() - t0, 2),
                      "error": (resp.get("error") or "").strip().splitlines()[-1:] or None})
            last = time.time()
        if stop:
            reason = "Claude stop command"
    finally:
        _log({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "event": "stop", "reason": reason})
        box.close()
        srv.close()
        try:
            os.remove(LOCK_FILE)
        except Exception:
            pass
        vs.ClrMessage()
        try:
            vs.ReDrawAll()
        except Exception:
            pass


def _direct(req_path):
    """Direct mode entry point, called by the MCP server through AppleScript.

    Reads one request (JSON) from req_path, runs it, writes the response to
    req_path + ".out". Never raises, so Vectorworks shows no error dialog.
    """
    t0 = time.time()
    msg, resp = {}, None
    try:
        with open(req_path, encoding="utf-8") as f:
            msg = json.load(f)
        if msg.get("cmd") == "stop":
            resp = {"ok": True, "result": "direct mode: no listener to stop"}
        else:
            resp, _ = _handle(msg)
            if msg.get("cmd") == "ping" and isinstance(resp.get("result"), dict):
                resp["result"]["mode"] = "direct"
                resp["result"]["state_keys"] = sorted(_state)[:20]
    except Exception:
        resp = {"ok": False, "error": traceback.format_exc(), "stdout": ""}
    try:
        tmp = req_path + ".out.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(resp, f)
        os.replace(tmp, req_path + ".out")
    except Exception:
        pass
    _log({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": "direct", "cmd": msg.get("cmd"),
          "tool": msg.get("tool"), "code": (msg.get("code") or "")[:4000],
          "ok": (resp or {}).get("ok"), "secs": round(time.time() - t0, 2),
          "error": ((resp or {}).get("error") or "").strip().splitlines()[-1:] or None})


# When exec'd by the palette script, start listening. When imported as a module
# (direct mode, name "vw_listener") only define everything. When exec'd inside a
# run_python call (namespace __vw_mcp__) only the helpers are defined, for testing.
if globals().get("__name__") not in ("__vw_mcp__", "vw_listener"):
    serve()
