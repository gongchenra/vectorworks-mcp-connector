"""
Vector PDF plan -> classed trace for Vectorworks  (connector tool, v0.7)
=========================================================================

Used by vw_mcp_server.py (vw_import_pdf) and from the command line:

    python pdf_vectors.py plan.pdf out.json --scale '1/8"' [--page 1] [--phase EX] [--profile ncs]
                          [--layer "A-PLAN"] [--preview out.png]

Reads the real linework of a CAD-exported PDF (not a scan) with PyMuPDF, sorts it into
roles by pen weight / grey / fill, chains connected segments into polylines, and writes
the trace JSON that draw_trace() in vw_listener.py draws.

Roles (v0, tuned on a CAD-exported condominium plan set, 2026-11-17):
  black stroke >= 1.3 pt      -> prop     property line
  black stroke >= 0.36 pt     -> wall
  black stroke, thinner       -> detail   fixtures, appliances, other thin linework
  grey stroke, hatches        -> pattern
  fill only, light (> 0.8)    -> dropped (masks, area tints)
  fill only, dark, < 40 pt    -> col      columns
  fill only, dark, larger     -> pattern
  text inside the plan        -> text
Then refine.py: leaves out dimension strings (keep_dims=True keeps them), joins touching pieces, rebuilds dashed rows as single lines (ovhd), finds
door swings (solid or dashed arcs -> true arcs, swing) and their leaves (door), window glass
(glaz) and frames (frame), outlines in a minor wall pen (walo) and millwork (mlwk); then (walls.py) joins wall lines into
closed wall shapes, one per connected run, and leaves out hatch inside them (wall_shapes=False: off).

Class names per role and phase come from a profile (tools/profiles/*.json, or your own in
private/profiles/); private/config.json picks the profile and the default layer.
"""
import collections
import json
import re
import sys

import os

import pymupdf as fitz

import refine as _refine

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the connector folder

def load_config():
    """private/config.json (not published): class_profile, default_layer."""
    try:
        with open(os.path.join(ROOT, "private", "config.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def load_profile(spec=None):
    """A profile dict. spec: a dict, a path to a .json, or a name looked up in
    private/profiles/ then tools/profiles/. Default: config's class_profile, else 'ncs'."""
    if isinstance(spec, dict):
        return spec
    spec = spec or load_config().get("class_profile") or "ncs"
    if spec.endswith(".json") and os.path.exists(os.path.expanduser(spec)):
        path = os.path.expanduser(spec)
    else:
        path = None
        for d in (os.path.join(ROOT, "private", "profiles"), os.path.join(ROOT, "tools", "profiles")):
            p = os.path.join(d, spec + ".json")
            if os.path.exists(p):
                path = p
                break
        if not path:
            raise ValueError("no class profile named %r" % spec)
    with open(path, encoding="utf-8") as f:
        prof = json.load(f)
    prof.setdefault("name", os.path.splitext(os.path.basename(path))[0])
    return prof


PREVIEW_COLORS = {"wall": (0, 0, 0), "detail": (0, 90, 200), "pattern": (175, 175, 175),
                  "col": (140, 0, 0), "prop": (0, 150, 0), "text": (150, 0, 150),
                  "swing": (230, 0, 0), "door": (255, 120, 0), "ovhd": (0, 170, 170),
                  "glaz": (0, 150, 255), "frame": (230, 0, 200), "walo": (0, 170, 0),
                  "mlwk": (170, 90, 0)}


def parse_scale(s):
    """Real inches per paper inch.  '1/8"' or '1/8"=1\\'-0"' -> 96;  '1:50' -> 50;  '96' -> 96."""
    s = str(s).strip().replace("’", "'").replace("”", '"').replace(" ", "")
    m = re.fullmatch(r"1:(\d+(?:\.\d+)?)", s)
    if m:
        return float(m.group(1))

    def frac(t):
        t = t.strip('"')
        if "-" in t and "/" in t:                      # 1-1/2
            a, b = t.split("-", 1)
            return float(a) + frac(b)
        if "/" in t:
            n, d = t.split("/")
            return float(n) / float(d)
        return float(t)
    if "=" in s:                                      # 1/8"=1'-0"
        left, right = s.split("=", 1)
        m = re.fullmatch(r"(\d+(?:\.\d+)?)'(?:-?(\d+(?:\.\d+)?)\"?)?", right)
        real = float(m.group(1)) * 12 + float(m.group(2) or 0) if m else frac(right)
        return real / frac(left)
    if s.endswith('"'):                               # 1/8"  (per foot)
        return 12.0 / frac(s)
    return float(s)


def _grey(t):
    return None if t is None else round(sum(t) / 3, 2)


def _kind(x):
    w = round(x.get("width") or 0, 2)
    s, f = _grey(x.get("color")), _grey(x.get("fill"))
    if s is None and f is not None:
        if f > 0.8:
            return None
        r = x["rect"]
        return "col" if max(r.width, r.height) < 40 else "pattern"
    if s == 0.0 and w >= 1.3:
        return "prop"
    if s == 0.0 and w >= 0.36:
        return "wall"
    if s == 0.0:
        return "detail"
    return "pattern"


def page_info(pdf):
    d = fitz.open(pdf)
    return [{"page": i + 1, "size_in": [round(p.mediabox.width / 72, 1), round(p.mediabox.height / 72, 1)],
             "rotation": p.rotation, "paths": len(p.get_drawings()), "images": len(p.get_images()),
             "words": len(p.get_text("words"))} for i, p in enumerate(d)]


def extract(pdf, scale='1/8"', page=1, layer=None, phase="EX", origin=(0.0, 0.0),
            clip=None, refine=True, profile=None, keep_dims=False, wall_shapes=True,
            real_walls=False, wall_height=None):
    """Returns (objs, info). objs: trace list for draw_trace, in document inches.

    clip: optional [x0, y0, x1, y1] as fractions of the unrotated page (0-1) to limit the
    plan area; default = the property line if there is one, else all wall linework.
    """
    prof = load_profile(profile)
    cls = prof["phases"][phase.upper()]
    if layer is None:                      # config default; "" = the active layer when drawn
        layer = load_config().get("default_layer", "")
    k = parse_scale(scale) / 72.0                     # real inches per PDF point
    d = fitz.open(pdf)
    pg = d[page - 1]
    pg.set_rotation(0)
    dr = pg.get_drawings()
    for x in dr:
        x["_k"] = _kind(x)

    ext = fitz.Rect()
    if clip:
        W, H = pg.mediabox.width, pg.mediabox.height
        ext = fitz.Rect(clip[0] * W, clip[1] * H, clip[2] * W, clip[3] * H)
        how = "clip"
    else:
        for x in dr:
            if x["_k"] == "prop":
                ext |= x["rect"]
        how = "property line"
        if ext.is_empty or ext.width < 50:
            ext = fitz.Rect()
            for x in dr:
                if x["_k"] == "wall":
                    ext |= x["rect"]
            how = "wall extents"
    pad = 15
    region = fitz.Rect(ext.x0 - pad, ext.y0 - pad, ext.x1 + pad, ext.y1 + pad)
    ox, oy = ext.x0, ext.y1
    X, Y = origin

    def P(p):
        return [round(X + (p.x - ox) * k, 3), round(Y + (oy - p.y) * k, 3)]

    objs, stats = [], collections.Counter()
    for x in dr:
        kind = x["_k"]
        # contains(), not intersects(): straight H/V lines have zero-area rects
        if not kind or not region.contains(x["rect"]):
            continue
        c = cls[kind]
        pen = {"_w": round(x.get("width") or 0, 2), "_s": _grey(x.get("color")),
               "_f": _grey(x.get("fill"))}
        chain = []

        def flush():
            if len(chain) >= 2:
                closed = len(chain) > 3 and chain[0] == chain[-1]
                objs.append({"c": c, "L": layer, "k": "poly" if closed else "line",
                             "p": chain[:-1] if closed else list(chain), "_g": kind, **pen})
                stats[c] += 1
            chain.clear()
        for it in x["items"]:
            if it[0] == "l":
                a, b = P(it[1]), P(it[2])
                if chain and chain[-1] == a:
                    chain.append(b)
                else:
                    flush()
                    chain.extend([a, b])
            elif it[0] in ("re", "qu"):
                flush()
                q = it[1].quad if it[0] == "re" else it[1]
                objs.append({"c": c, "L": layer, "k": "poly", "_g": kind, **pen,
                             "p": [P(q.ul), P(q.ur), P(q.lr), P(q.ll)]})
                stats[c] += 1
            elif it[0] == "c":                        # bezier: keep end points via 8 samples
                flush()
                p0, p1, p2, p3 = it[1:5]
                pts = []
                for i in range(9):
                    t = i / 8
                    q = (p0 * (1 - t) ** 3 + p1 * 3 * t * (1 - t) ** 2 + p2 * 3 * t * t * (1 - t)
                         + p3 * t ** 3)
                    pts.append(P(q))
                objs.append({"c": c, "L": layer, "k": "line", "p": pts, "_g": kind, **pen})
                stats[c] += 1
        flush()

    for b in pg.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            s = " ".join(sp["text"].strip() for sp in ln["spans"] if sp["text"].strip())
            r = fitz.Rect(ln["bbox"])
            if s and region.contains(r):
                q0, q1 = P(fitz.Point(r.x0, r.y1)), P(fitz.Point(r.x1, r.y0))
                objs.append({"c": cls["text"], "L": layer, "k": "text", "_g": "text",
                             "p": P(fitz.Point(r.x0, r.y0)), "s": s,
                             "_bb": [min(q0[0], q1[0]), min(q0[1], q1[1]),
                                     max(q0[0], q1[0]), max(q0[1], q1[1])],
                             "_dir": [round(ln["dir"][0], 3), round(-ln["dir"][1], 3)]})
                stats[cls["text"]] += 1

    if refine:
        objs, rinfo = _refine.refine(objs, cls, keep_dims=keep_dims, wall_shapes=wall_shapes)
        if real_walls and wall_shapes:                  # 2.12: wall shapes -> Vectorworks walls
            import importlib, wall_lines as _wl
            importlib.reload(_wl)
            objs, wrep = _wl.to_walls(objs, cls["wall"], wall_height)
            rinfo["real_walls"] = wrep
        stats = collections.Counter(o["c"] for o in objs)
    else:
        rinfo = None
    info = {"pdf": pdf, "page": page, "objects": len(objs), "by_class": dict(stats),
            "refine": rinfo,
            "plan_ft": [round(ext.width * k / 12, 1), round(ext.height * k / 12, 1)],
            "plan_from": how, "real_in_per_pt": round(k, 4), "layer": layer,
            "phase": phase.upper(), "profile": prof.get("name"),
            "create_missing_classes": bool(prof.get("create_missing_classes")), "origin": [X, Y],
            "segments_in_pdf": sum(len(x["items"]) for x in dr)}
    return objs, info


def check_scale(objs):
    """Most common spacing (inches) of short parallel lines in either direction: stair
    treads read about 10-11 in. Returns (spacing, count) or None."""
    best = None
    for axis in (0, 1):
        xs = collections.Counter()
        for o in objs:
            if o["k"] not in ("line", "poly"):
                continue
            for a, b in zip(o["p"], o["p"][1:]):
                if abs(a[axis] - b[axis]) < 0.2 and 20 < abs(a[1 - axis] - b[1 - axis]) < 60:
                    xs[round(a[axis], 1)] += 1
        v = sorted(xs)
        gaps = collections.Counter(round(v[i + 1] - v[i]) for i in range(len(v) - 1)
                                   if 6 <= v[i + 1] - v[i] <= 14)
        if gaps:
            g = gaps.most_common(1)[0]
            if not best or g[1] > best[1]:
                best = g
    return best


def preview(objs, out_png, max_px=1600):
    from PIL import Image, ImageDraw
    import math
    pts = [p for o in objs if o["k"] != "arc" for p in (o["p"] if o["k"] != "text" else [o["p"]])]
    if not pts:
        return None
    X0, Y0 = min(p[0] for p in pts), min(p[1] for p in pts)
    X1, Y1 = max(p[0] for p in pts), max(p[1] for p in pts)
    S = min(max_px / max(X1 - X0, 1), max_px * 0.7 / max(Y1 - Y0, 1))
    im = Image.new("RGB", (int((X1 - X0) * S) + 20, int((Y1 - Y0) * S) + 20), "white")
    dd = ImageDraw.Draw(im)

    def T(p):
        return ((p[0] - X0) * S + 10, (Y1 - p[1]) * S + 10)
    for o in sorted(objs, key=lambda o: (o["_g"] in ("swing", "door", "ovhd", "glaz", "frame", "walo", "mlwk"),
                                         o["_g"] == "wall")):
        col = PREVIEW_COLORS.get(o["_g"], (0, 0, 0))
        if o["k"] == "text":
            dd.text(T(o["p"]), o["s"], fill=col)
            continue
        if o["k"] == "arc":
            (cx, cy), r = o["ctr"], o["r"]
            q = [T((cx + r * math.cos(math.radians(o["a0"] + o["sw"] * t / 16)),
                    cy + r * math.sin(math.radians(o["a0"] + o["sw"] * t / 16)))) for t in range(17)]
            dd.line(q, fill=col, width=2)
            continue
        q = [T(p) for p in o["p"]] + ([T(o["p"][0])] if o["k"] == "poly" else [])
        dd.line(q, fill=col, width=2 if o["_g"] in ("wall", "door", "ovhd", "glaz", "walo", "mlwk") else 1)
    im.save(out_png)
    return out_png


def write_trace(objs, out_json):
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump([{k: v for k, v in o.items() if not k.startswith("_")} for o in objs], f)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("out")
    ap.add_argument("--scale", default='1/8"')
    ap.add_argument("--page", type=int, default=1)
    ap.add_argument("--phase", default="EX")
    ap.add_argument("--layer", default=None)
    ap.add_argument("--profile", default=None)
    ap.add_argument("--preview")
    a = ap.parse_args()
    objs, info = extract(a.pdf, a.scale, a.page, a.layer, a.phase, profile=a.profile)
    write_trace(objs, a.out)
    if a.preview:
        preview(objs, a.preview)
    info["tread_check"] = check_scale(objs)
    print(json.dumps(info, indent=1))
