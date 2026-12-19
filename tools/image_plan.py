"""
Image plan -> classed trace for Vectorworks  (connector tool, v0.2, 2026-12-03)
==============================================================================

Used by vw_mcp_server.py (vw_import_image). For plans that are only a picture: a JPG/PNG/
WEBP, a screenshot, or a scanned PDF page (rendered at 200 dpi).

1. Walls: finds the wall fill colour (the colour whose pixels form the thickest areas),
   makes a wall mask, drops specks and thin lines, and outlines each connected run of wall
   as one closed shape (holes kept). Edges within 4 degrees of horizontal/vertical are
   straightened and lined up with each other; slanted walls stay slanted (straight=False: off).
2. Scale: from reference lengths read off the image (refs: [x0,y0,x1,y1,"13'-6\""], e.g.
   a room between wall faces, or a scale bar), or the overall width and/or depth of the
   walls found (outside faces), or inches per pixel. Across and up-down get their own scale.
3. Doors, glass, other lines: read by Claude from gridded zoom crops (crop=...) and passed
   in `items` (image pixel coordinates), because door symbols vary too much between offices
   to find reliably by code yet.

Accuracy on two test plans (2026-11-24): a 1237 px marketing plan, scale from one room label,
checked against the vector CAD version: wall edges median 0.4 in, 90% within 2.4 in, scale
0.5% off. A 1401 px plan with overall dimensions: room sizes within 1 in, worst 3 in.
"""
import json
import math
import os
import re

import numpy as np

try:
    import cv2
except Exception:          # pragma: no cover
    cv2 = None
from PIL import Image, ImageDraw


# ------------------------------------------------------------------ loading
def load_image(path, page=1, dpi=200):
    path = os.path.expanduser(path)
    if path.lower().endswith(".pdf"):
        import pymupdf as fitz
        doc = fitz.open(path)
        pg = doc[page - 1]
        pix = pg.get_pixmap(dpi=dpi)
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    else:
        im = Image.open(path).convert("RGB")
    return im


def parse_len(s):
    """'45\\'-6"' / "45'6" / '45.5' (feet) / '546in' -> inches."""
    s = str(s).strip().replace("’", "'").replace("”", '"').replace("''", '"')
    if not s:
        return None
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*in(?:ch(?:es)?)?\s*$", s)
    if m:
        return float(m.group(1))
    m = re.match(r"""^\s*(\d+(?:\.\d+)?)\s*'\s*-?\s*(?:(\d+(?:\.\d+)?)(?:\s+(\d+)/(\d+))?\s*"?)?\s*$""", s)
    if m:
        ft = float(m.group(1))
        inch = float(m.group(2) or 0)
        if m.group(3):
            inch += float(m.group(3)) / float(m.group(4))
        return ft * 12 + inch
    m = re.match(r'^\s*(\d+(?:\.\d+)?)\s*"\s*$', s)
    if m:
        return float(m.group(1))
    return float(s) * 12          # plain number = feet


def fmt_ftin(v):
    v = int(round(v))
    return "%d'-%d\"" % (v // 12, v % 12)


# ------------------------------------------------------------------ wall mask
def _clip(a, clip):
    h, w = a.shape[:2]
    if not clip:
        return 0, 0, w, h
    x0, y0, x1, y1 = clip
    return int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)


def wall_mask(a, wall_color="auto", tol=40, kernel=0):
    """a: HxWx3 uint8. Returns (mask uint8, colour used, kernel used)."""
    f = a.astype(np.int32)
    light = f.mean(axis=2)
    cand = light < 215
    if wall_color and wall_color != "auto":
        col = np.array([int(wall_color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)])
    else:
        # the colour whose pixels survive an opening best = thick filled areas
        q = (f[cand] // 24) * 24 + 12
        if len(q) == 0:
            raise ValueError("no dark or coloured pixels found")
        keys, counts = np.unique(q, axis=0, return_counts=True)
        order = np.argsort(-counts)[:12]
        scored = []
        for k in order:
            c = keys[k]
            m = (np.abs(f - c).max(axis=2) <= 20).astype(np.uint8)
            mo = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
            scored.append((int(mo.sum()), float(c.mean()), c))
        top = max(s for s, _, _ in scored)
        # walls are usually the darkest colour that forms solid areas (room tints are lighter)
        best = min((t for t in scored if t[0] >= 0.25 * top), key=lambda t: t[1])[2]
        sel = np.abs(f - best).max(axis=2) <= 20
        col = np.median(f[sel], axis=0)
    dist = np.abs(f - col).max(axis=2)
    m = dist <= tol
    # darker outline strokes of the same hue next to the fill (layered walls)
    chroma_w = col.max() - col.min()
    chroma = f.max(axis=2) - f.min(axis=2)
    darker = (light < col.mean()) & (light > 25) & (np.abs(chroma - chroma_w) < 18)
    near = cv2.dilate(m.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    m = (m | (darker & near)).astype(np.uint8)
    if not kernel:
        # thickness of the walls found -> how thin a line is "not a wall"
        m3 = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        n3, lab3, st3, _ = cv2.connectedComponentsWithStats(m3)
        small = np.where(st3[:, 4] < 400)[0]
        m3[np.isin(lab3, small[small > 0])] = 0          # ignore text and specks
        dt = cv2.distanceTransform(m3, cv2.DIST_L2, 3)
        ridge = dt[(dt > 0) & (dt == cv2.dilate(dt, np.ones((3, 3), np.uint8)))]
        typ = float(np.percentile(ridge, 75)) * 2 if len(ridge) else 6
        # grey or black walls share their colour with furniture and fixture lines, so thin
        # lines are filtered harder; a coloured wall fill is distinctive, so thin partitions stay
        kernel = 5 if (typ >= 10 and chroma_w < 12) else 3
        # v0.2: also wider than the plan's ordinary drawn lines (door leaves, fixtures, text),
        # so walls that touch those lines are not joined to them (a test plan: rooms came out as holes
        # of one big shape), but still thinner than the walls themselves
        ink = (light < 200).astype(np.uint8)
        dti = cv2.distanceTransform(ink, cv2.DIST_L2, 3)
        ri = dti[(dti > 0) & (dti == cv2.dilate(dti, np.ones((3, 3), np.uint8)))]
        w_line = float(np.median(ri)) * 2 if len(ri) else 2.0
        k2 = int(round(w_line * 1.5)) | 1
        if k2 > kernel and k2 < 0.8 * typ:
            kernel = k2
    if kernel > 1:
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((kernel, kernel), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    # drop specks and small isolated marks
    n, lab, st, _ = cv2.connectedComponentsWithStats(m)
    big = max(st[1:, 4]) if n > 1 else 0
    for i in range(1, n):
        if st[i, 4] < max(80, 0.002 * big) or (st[i, 2] < 25 and st[i, 3] < 25):
            m[lab == i] = 0
    return m, [int(v) for v in col], kernel


# ------------------------------------------------------------------ outlines
def _line_of(a, b):
    return (a[0], a[1], b[0] - a[0], b[1] - a[1])


def _intersect(l1, l2):
    x1, y1, dx1, dy1 = l1
    x2, y2, dx2, dy2 = l2
    den = dx1 * dy2 - dy1 * dx2
    if abs(den) < 1e-9:
        return None
    t = ((x2 - x1) * dy2 - (y2 - y1) * dx2) / den
    return [x1 + t * dx1, y1 + t * dy1]


def straighten(poly, snap_deg=4.0, min_edge=2.5):
    """poly: list of [x,y]. Edges near horizontal/vertical become exactly H/V; others stay."""
    p = [list(map(float, v)) for v in poly]
    changed = True
    while changed and len(p) > 3:
        changed = False
        for i in range(len(p)):
            a, b = p[i], p[(i + 1) % len(p)]
            if math.hypot(a[0] - b[0], a[1] - b[1]) < min_edge:
                p.pop((i + 1) % len(p))
                changed = True
                break
    n = len(p)
    if n < 3:
        return p, 0, 0
    edges = []
    for i in range(n):
        a, b = p[i], p[(i + 1) % n]
        ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180
        if min(ang, 180 - ang) <= snap_deg:
            edges.append(("H", (a[1] + b[1]) / 2, a, b))
        elif abs(ang - 90) <= snap_deg:
            edges.append(("V", (a[0] + b[0]) / 2, a, b))
        else:
            edges.append(("F", None, a, b))
    # merge runs of the same H/V kind
    merged = []
    for e in edges:
        if merged and e[0] in "HV" and merged[-1][0] == e[0] and abs(merged[-1][1] - e[1]) < 2.5:
            k, c, a, _ = merged[-1]
            merged[-1] = (k, (c + e[1]) / 2, a, e[3])
        else:
            merged.append(e)
    if len(merged) > 1 and merged[0][0] in "HV" and merged[0][0] == merged[-1][0] \
            and abs(merged[0][1] - merged[-1][1]) < 2.5:
        k, c, _, b = merged[0]
        merged[0] = (k, (c + merged[-1][1]) / 2, merged[-1][2], b)
        merged.pop()
    hv_len = sum(math.hypot(e[3][0] - e[2][0], e[3][1] - e[2][1]) for e in merged if e[0] != "F")
    all_len = sum(math.hypot(e[3][0] - e[2][0], e[3][1] - e[2][1]) for e in merged)

    def as_line(e):
        k, c, a, b = e
        if k == "H":
            return (a[0], c, 1.0, 0.0)
        if k == "V":
            return (c, a[1], 0.0, 1.0)
        return _line_of(a, b)
    out = []
    m = len(merged)
    for i in range(m):
        e0, e1 = merged[i - 1], merged[i]
        v = _intersect(as_line(e0), as_line(e1))
        out.append(v if v else list(e1[2]))
    return out, hv_len, all_len


def snap_axes(polys, tol=2.5):
    """Line up nearly equal x values (vertical faces) and y values across all shapes."""
    for axis in (0, 1):
        vals = sorted({round(v[axis], 3) for p in polys for v in p})
        groups, cur = [], [vals[0]] if vals else []
        for v in vals[1:]:
            if v - cur[-1] <= tol:
                cur.append(v)
            else:
                groups.append(cur)
                cur = [v]
        if cur:
            groups.append(cur)
        mp = {}
        for g in groups:
            med = float(np.median(g))
            for v in g:
                mp[v] = med
        for p in polys:
            for v in p:
                v[axis] = mp[round(v[axis], 3)]
    return polys


def outline(mask, eps=1.5, straight=True):
    cnts, hier = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    shapes, hv, tot = [], 0.0, 0.0
    if hier is None:
        return shapes, 0.0
    for i, c in enumerate(cnts):
        if hier[0][i][3] != -1 or cv2.contourArea(c) < 60:
            continue
        rings = [c]
        k = hier[0][i][2]
        while k != -1:
            if cv2.contourArea(cnts[k]) > 60:
                rings.append(cnts[k])
            k = hier[0][k][0]
        out = []
        for r in rings:
            ap = cv2.approxPolyDP(r, eps, True)[:, 0, :].tolist()
            if straight:
                ap, a, b = straighten(ap)
                hv += a
                tot += b
            if len(ap) >= 3:
                out.append(ap)
        if out:
            shapes.append(out)
    if straight:
        flat = [r for s in shapes for r in s]
        snap_axes(flat)
    return _valid(shapes), (hv / tot if tot else 0.0)


def _valid(shapes):
    """v0.2: straightening can make an outline cross itself, or a hole touch or cross the
    outside edge; Vectorworks then draws a wrong shape (a test plan: rooms lost, objects missing).
    Repair each shape into clean polygons, each with its own holes."""
    from shapely.geometry import Polygon, MultiPolygon, GeometryCollection
    from shapely.validation import make_valid
    out = []
    for s in shapes:
        try:
            pg = Polygon(s[0], s[1:])
        except Exception:
            continue
        if not pg.is_valid:
            pg = make_valid(pg)
        parts = []
        if isinstance(pg, Polygon):
            parts = [pg]
        elif isinstance(pg, (MultiPolygon, GeometryCollection)):
            parts = [g for g in pg.geoms if isinstance(g, Polygon)]
            for g in pg.geoms:
                if isinstance(g, MultiPolygon):
                    parts.extend(g.geoms)
        for g in parts:
            g = g.buffer(0)
            for q in (g.geoms if isinstance(g, MultiPolygon) else [g]):
                if q.is_empty or q.area < 60:
                    continue
                q = q.simplify(0.05)
                ring = [list(v) for v in list(q.exterior.coords)[:-1]]
                holes = [[list(v) for v in list(h.coords)[:-1]] for h in q.interiors
                         if Polygon(h).area >= 60]
                out.append([ring] + holes)
    return out


# ------------------------------------------------------------------ images for Claude
def _grid(im, box, k, step):
    x0, y0, x1, y1 = box
    c = im.crop(box).resize(((x1 - x0) * k, (y1 - y0) * k), Image.LANCZOS)
    d = ImageDraw.Draw(c)
    for x in range((x0 // step + 1) * step, x1, step):
        big = x % (step * 2) == 0
        d.line([((x - x0) * k, 0), ((x - x0) * k, 10 if big else 4)], fill=(255, 0, 0))
        if x % (step * 4) == 0:
            d.text(((x - x0) * k + 2, 12), str(x), fill=(255, 0, 0))
    for y in range((y0 // step + 1) * step, y1, step):
        big = y % (step * 2) == 0
        d.line([(0, (y - y0) * k), (10 if big else 4, (y - y0) * k)], fill=(255, 0, 0))
        if y % (step * 4) == 0:
            d.text((12, (y - y0) * k + 2), str(y), fill=(255, 0, 0))
    return c


def crop_image(im, box, out_png, max_px=900):
    x0, y0, x1, y1 = [int(v) for v in box]
    w, h = x1 - x0, y1 - y0
    k = max(1, min(6, int(max_px / max(w, h))))
    step = 5 if k >= 3 else (10 if k == 2 else 25)
    _grid(im, (x0, y0, x1, y1), k, step).save(out_png)
    return {"crop_px": [x0, y0, x1, y1], "zoom": k, "tick_px": step,
            "note": "Red ticks every %d image px, labels every %d. Read door hinges, radii and "
                    "glass lines in these image pixel coordinates." % (step, step * 4)}


def preview(im, shapes, items_px, out_png, max_px=1400):
    vis = im.copy()
    d = ImageDraw.Draw(vis)
    for s in shapes:
        for r in s:
            d.line([tuple(v) for v in r] + [tuple(r[0])], fill=(255, 0, 0), width=2)
    for kind, g in items_px:
        if kind == "arc":
            (cx, cy), r, a0, a1 = g
            lo, hi = sorted((a0, a1))
            d.arc([cx - r, cy - r, cx + r, cy + r], lo, hi, fill=(0, 90, 255), width=2)
        else:
            d.line([tuple(g[0]), tuple(g[1])], fill=(0, 90, 255) if kind == "door" else (0, 170, 0), width=2)
    W, H = vis.size
    step = 50 if max(W, H) < 2500 else 100
    for x in range(0, W, step):
        d.line([(x, 0), (x, 8 if x % (step * 2) else 16)], fill=(255, 0, 0))
        if x % (step * 2) == 0:
            d.text((x + 2, 18), str(x), fill=(255, 0, 0))
    for y in range(0, H, step):
        d.line([(0, y), (8 if y % (step * 2) else 16, y)], fill=(255, 0, 0))
        if y % (step * 2) == 0:
            d.text((18, y + 2), str(y), fill=(255, 0, 0))
    if max(W, H) > max_px:
        f = max_px / max(W, H)
        vis = vis.resize((int(W * f), int(H * f)), Image.LANCZOS)
    vis.save(out_png)


# ------------------------------------------------------------------ items
_DIRS = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def _dir(v):
    if isinstance(v, str):
        return _DIRS[v.strip().lower()]
    return (float(v[0]), float(v[1]))


# ------------------------------------------------------------------ main
def trace(path, width="", depth="", in_per_px=0.0, refs=None, page=1, phase="EX", layer=None,
          origin=(0.0, 0.0), clip=None, wall_color="auto", straight=True, items=None,
          profile=None, real_walls=False, wall_height=None):
    """Returns (objs, info, image, shapes_px, items_px)."""
    if cv2 is None:
        raise RuntimeError("opencv is not installed (quit and reopen Claude after the 2.8 update)")
    import pdf_vectors as pv
    prof = pv.load_profile(profile)
    cls = prof["phases"][phase.upper()]
    cfg = pv.load_config()
    if layer is None:
        layer = cfg.get("default_layer", "")
    im = load_image(path, page)
    a = np.array(im)
    X0, Y0, X1, Y1 = _clip(a, clip)
    sub = np.zeros(a.shape[:2], np.uint8)
    mask, col, kern = wall_mask(a[Y0:Y1, X0:X1], wall_color)
    sub[Y0:Y1, X0:X1] = mask
    mask = sub
    if not mask.any():
        raise ValueError("no walls found - try wall_color='#rrggbb' or a clip")
    shapes, hv_share = outline(mask, straight=bool(straight))
    pts = np.array([v for s in shapes for r in s for v in r])
    xmin, ymin = pts.min(axis=0)
    xmax, ymax = pts.max(axis=0)
    wpx, hpx = xmax - xmin, ymax - ymin
    W = parse_len(width) if width else None
    D = parse_len(depth) if depth else None
    ref_h, ref_v = [], []                  # reference lengths read off the image
    for r in refs or []:
        x0, y0, x1, y1 = [float(v) for v in r[:4]]
        ln = parse_len(r[4])
        dx, dy = abs(x1 - x0), abs(y1 - y0)
        if dx >= 3 * dy:
            ref_h.append(ln / math.hypot(dx, dy))
        elif dy >= 3 * dx:
            ref_v.append(ln / math.hypot(dx, dy))
        else:
            ref_h.append(ln / math.hypot(dx, dy))
            ref_v.append(ln / math.hypot(dx, dy))
    if in_per_px:
        sx = sy = float(in_per_px)
    elif ref_h or ref_v:
        sx = float(np.median(ref_h)) if ref_h else float(np.median(ref_v))
        sy = float(np.median(ref_v)) if ref_v else sx
    elif W and D:
        sx, sy = W / wpx, D / hpx
    elif W:
        sx = sy = W / wpx
    elif D:
        sx = sy = D / hpx
    else:
        raise ValueError("give the overall width and/or depth, refs, or in_per_px")
    ox, oy = origin

    def T(x, y):
        return [round(ox + (x - xmin) * sx, 3), round(oy + (ymax - y) * sy, 3)]
    L = layer or ""
    objs = []
    from shapely.geometry import Polygon
    for s in shapes:
        o = {"c": cls["wall"], "L": L, "k": "poly", "_g": "wall", "_ws": True, "p": [T(*v) for v in s[0]]}
        if len(s) > 1:
            o["holes"] = [[T(*v) for v in r] for r in s[1:]]
        objs.append(o)
    wrep = None
    if real_walls:                                       # 2.12: wall shapes -> Vectorworks walls
        import importlib, wall_lines as _wl
        importlib.reload(_wl)
        objs, wrep = _wl.to_walls(objs, cls["wall"], wall_height)
    items_px = []
    sm = (sx + sy) / 2
    for it in items or []:
        if "door" in it:
            h = it["door"]
            hx, hy, r = float(h[0]), float(h[1]), float(h[2])
            cd, od = _dir(h[3]), _dir(h[4])
            a0 = math.degrees(math.atan2(-cd[1], cd[0]))
            a1 = math.degrees(math.atan2(-od[1], od[0]))
            sw = (a1 - a0 + 180) % 360 - 180
            hc = T(hx, hy)
            # the arc radius follows the axis the closed leaf lies along
            rr = r * (sx if abs(cd[0]) >= abs(cd[1]) else sy)
            objs.append({"c": cls["swing"], "L": L, "k": "arc", "_g": "swing", "ctr": hc,
                         "r": round(rr, 3), "a0": round(a0, 2), "sw": round(sw, 2)})
            n = math.hypot(*od)
            objs.append({"c": cls["door"], "L": L, "k": "line", "_g": "door",
                         "p": [hc, [round(hc[0] + rr * od[0] / n, 3), round(hc[1] - rr * od[1] / n, 3)]]})
            ia0 = math.degrees(math.atan2(cd[1], cd[0]))
            ia1 = math.degrees(math.atan2(od[1], od[0]))
            items_px.append(("arc", ((hx, hy), r, ia0, ia0 + ((ia1 - ia0 + 180) % 360 - 180))))
            items_px.append(("door", ((hx, hy), (hx + r * od[0] / n, hy + r * od[1] / n))))
        elif "glass" in it:
            x0, y0, x1, y1 = [float(v) for v in it["glass"][:4]]
            gap = float(it["glass"][4]) if len(it["glass"]) > 4 else 0
            role = "glaz" if cls.get("glaz") else "detail"
            if gap:
                dx, dy = x1 - x0, y1 - y0
                n = math.hypot(dx, dy) or 1
                nx, ny = -dy / n * gap / 2, dx / n * gap / 2
                segs = [((x0 + nx, y0 + ny), (x1 + nx, y1 + ny)), ((x0 - nx, y0 - ny), (x1 - nx, y1 - ny))]
            else:
                segs = [((x0, y0), (x1, y1))]
            for a_, b_ in segs:
                objs.append({"c": cls[role], "L": L, "k": "line", "_g": role, "p": [T(*a_), T(*b_)]})
                items_px.append(("glass", (a_, b_)))
        elif "line" in it:
            x0, y0, x1, y1 = [float(v) for v in it["line"][:4]]
            role = it["line"][4] if len(it["line"]) > 4 else "detail"
            objs.append({"c": cls.get(role) or cls["detail"], "L": L, "k": "line", "_g": role,
                         "p": [T(x0, y0), T(x1, y1)]})
            items_px.append(("glass", ((x0, y0), (x1, y1))))
    info = {"image": os.path.expanduser(path), "image_px": [im.width, im.height],
            "wall_color": "#%02x%02x%02x" % tuple(col), "thin_line_filter_px": kern,
            "walls_px_box": [round(float(xmin), 1), round(float(ymin), 1), round(float(xmax), 1), round(float(ymax), 1)],
            "straightened": bool(straight),
            "share_of_edges_square": round(hv_share, 2),
            "in_per_px": [round(sx, 4), round(sy, 4)],
            "overall": [fmt_ftin(wpx * sx), fmt_ftin(hpx * sy)],
            "wall_shapes": len(shapes), "objects": len(objs),
            "by_class": {}, "layer": L or "(active layer)", "phase": phase.upper(),
            "profile": prof.get("name"), "create_missing_classes": bool(prof.get("create_missing_classes"))}
    if abs((sx - sy) / sx) > 0.02:
        info["warning"] = ("Across and up-down scales are %.1f%% apart: the image may be stretched, or "
                           "a dimension is measured to a different face." % (100 * abs(sx - sy) / sx))
    if ref_h or ref_v:
        info["refs_in_per_px"] = {"across": [round(v, 4) for v in ref_h], "up_down": [round(v, 4) for v in ref_v]}
    if wrep:
        info["real_walls"] = wrep
    for o in objs:
        info["by_class"][o["c"]] = info["by_class"].get(o["c"], 0) + 1
    return objs, info, im, shapes, items_px


