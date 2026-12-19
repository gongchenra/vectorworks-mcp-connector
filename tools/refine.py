"""Post-extraction clean-up for pdf_vectors (v0.7).

refine(objs, phase) works in document inches on the trace list from extract():
  1. join     open polylines of one group whose ends touch (only where exactly two meet)
  2. dashes   rows of 3+ short, evenly spaced, collinear pieces -> one line
              detail rows -> overhead class; property-line rows -> one prop line
  3. swings   open polylines that fit a circular arc, r 18-48 in, sweep 60-110 deg
              -> true arc in the swing class
  4. leaves   thin rectangles (0.75-3.5 in x 0.8-1.2 r) touching a swing's hinge
              -> door class
  5. glazing  thin straight pieces spanning a gap in a thick wall (faces parallel on both
              sides, >= 8 in apart, ending at its ends) -> glaz; small minor-pen shapes at a
              glass end -> frame
  6. outline  a "minor" wall pen (not the busiest; >= 75% of its shapes under 14 in): its
              long shapes -> walo (parapets, low walls), small ones elsewhere -> detail
  7. millwork thin-pen shapes 18-26 in deep and >= 42 in long -> mlwk (counters, vanities)
  0. dimensions (v0.6) dimension texts (23'-3", 100'-0" [LOT], 8"), the line each sits
              beside, and the ticks and extension lines along it are left out (keep_dims=True
              keeps them; with a 'dims' role they go to that class). Walls are never touched.
Class names per role come from the caller's profile; roles it lacks are skipped.
Tuned on one plan set (2026-11-24): pens differ between offices, so check the preview.
"""
import math
import re
from collections import defaultdict

JOIN_GROUPS = ("detail", "prop", "wall", "pattern")
DASH_GROUPS = ("detail", "prop")


def _d(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _key(p, q=0.05):
    return (round(p[0] / q), round(p[1] / q))


# ---------------------------------------------------------------- 1. join
def join(objs):
    out = [o for o in objs if not (o["k"] == "line" and o["_g"] in JOIN_GROUPS)]
    lines = [o for o in objs if o["k"] == "line" and o["_g"] in JOIN_GROUPS]
    ends = defaultdict(list)
    for i, o in enumerate(lines):
        for e in (0, 1):
            ends[(o["c"], _key(o["p"][-1 if e else 0]))].append((i, e))
    used = [False] * len(lines)

    def partner(i, e):
        lst = ends[(lines[i]["c"], _key(lines[i]["p"][-1 if e else 0]))]
        if len(lst) != 2:
            return None
        return next(((j, f) for j, f in lst if j != i), None)

    for i in range(len(lines)):
        if used[i]:
            continue
        used[i] = True
        pts = list(lines[i]["p"])
        cur, e = i, 1                                  # grow forward
        while True:
            nx = partner(cur, e)
            if not nx or used[nx[0]]:
                break
            j, f = nx
            used[j] = True
            seg = lines[j]["p"] if f == 0 else lines[j]["p"][::-1]
            pts += seg[1:]
            cur, e = j, 1 - f
        cur, e = i, 0                                  # grow backward
        while True:
            nx = partner(cur, e)
            if not nx or used[nx[0]]:
                break
            j, f = nx
            used[j] = True
            seg = lines[j]["p"] if f == 1 else lines[j]["p"][::-1]
            pts = seg[:-1] + pts
            cur, e = j, 1 - f
        o = dict(lines[i])
        if len(pts) > 3 and _d(pts[0], pts[-1]) < 0.05:
            o["k"], o["p"] = "poly", pts[:-1]
        else:
            o["p"] = pts
        out.append(o)
    return out


# ---------------------------------------------------------------- 2. dashes
def _straight(o, tol=0.15):
    p = o["p"]
    a, b = p[0], p[-1]
    L = _d(a, b)
    if L < 0.3:
        return None
    for q in p[1:-1]:
        if abs((b[0] - a[0]) * (a[1] - q[1]) - (a[0] - q[0]) * (b[1] - a[1])) / L > tol:
            return None
    return a, b, L


def dashes(objs, max_dash=14.0, max_gap=14.0):
    cand, rest = [], []
    for o in objs:
        s = o["k"] == "line" and o["_g"] in DASH_GROUPS and _straight(o)
        if s and s[2] <= max_dash:
            cand.append((o, s))
        else:
            rest.append(o)
    grid = defaultdict(list)
    for i, (o, (a, b, L)) in enumerate(cand):
        for p in (a, b):
            grid[(int(p[0] // max_gap), int(p[1] // max_gap))].append(i)
    used = [False] * len(cand)

    def nxt(cls, tip, u):
        gx, gy = int(tip[0] // max_gap), int(tip[1] // max_gap)
        best = None
        for cx in (gx - 1, gx, gx + 1):
            for cy in (gy - 1, gy, gy + 1):
                for j in grid[(cx, cy)]:
                    if used[j] or cand[j][0]["c"] != cls:
                        continue
                    a, b, L = cand[j][1]
                    v = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
                    if abs(u[0] * v[1] - u[1] * v[0]) > 0.14:      # > 8 deg apart
                        continue
                    near, far = (a, b) if _d(a, tip) < _d(b, tip) else (b, a)
                    w = (near[0] - tip[0], near[1] - tip[1])
                    along = w[0] * u[0] + w[1] * u[1]
                    off = abs(w[0] * u[1] - w[1] * u[0])
                    if 0.3 < along < max_gap and off < 0.4 and (not best or along < best[0]):
                        best = (along, j, near, far)
        return best

    for i in range(len(cand)):
        if used[i]:
            continue
        o, (a, b, L) = cand[i]
        used[i] = True
        u = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
        row, members, gaps = [a, b], [i], []
        for sign in (1, -1):
            tip = row[-1] if sign == 1 else row[0]
            uu = (u[0] * sign, u[1] * sign)
            while True:
                hit = nxt(o["c"], tip, uu)
                if not hit:
                    break
                along, j, near, far = hit
                used[j] = True
                members.append(j)
                gaps.append(along)
                row = row + [near, far] if sign == 1 else [far, near] + row
                tip = far
        ok = (len(members) >= 3 and max(gaps) <= 3 * min(gaps) + 0.5) or \
             (o["_g"] == "prop" and len(members) >= 2)
        if not ok:
            rest += [cand[m][0] for m in members]
            continue
        n = dict(o)
        n["p"] = [row[0], row[-1]]
        n["_dash"] = len(members)
        n["_g"] = "prop" if o["_g"] == "prop" else "ovhd"
        rest.append(n)
    return rest


# ---------------------------------------------------------------- 3. swings
def _circle(p, q, r):
    ax, ay = p
    bx, by = q
    cx, cy = r
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-9:
        return None
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay)
          + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx)
          + (cx * cx + cy * cy) * (bx - ax)) / d
    return (ux, uy), _d((ux, uy), p)


def _ang(c, p):
    return math.degrees(math.atan2(p[1] - c[1], p[0] - c[0]))


def as_arc(o, rmin=18, rmax=48, smin=60, smax=110, tol=0.6):
    p = o["p"]
    if o["k"] != "line" or len(p) < 5:
        return None
    fit = _circle(p[0], p[len(p) // 2], p[-1])
    if not fit:
        return None
    c, r = fit
    if not rmin <= r <= rmax or max(abs(_d(c, q) - r) for q in p) > tol:
        return None
    a0, am, a1 = _ang(c, p[0]), _ang(c, p[len(p) // 2]), _ang(c, p[-1])
    sw = (a1 - a0 + 540) % 360 - 180
    mid = (am - a0 + 540) % 360 - 180
    if not (0 < mid / sw < 1) or not smin <= abs(sw) <= smax:
        return None
    return c, r, a0, sw


def _length(p):
    return sum(_d(a, b) for a, b in zip(p, p[1:]))


def _split_corners(p, max_turn=45):
    """Split a polyline where it turns sharply (a dash glued to a leaf, an L, a pie)."""
    parts, cur = [], [p[0]]
    for i in range(1, len(p) - 1):
        cur.append(p[i])
        a, b, c = p[i - 1], p[i], p[i + 1]
        u = math.atan2(b[1] - a[1], b[0] - a[0])
        v = math.atan2(c[1] - b[1], c[0] - b[0])
        turn = abs((math.degrees(v - u) + 540) % 360 - 180)
        if turn > max_turn:
            parts.append(cur)
            cur = [p[i]]
    cur.append(p[-1])
    parts.append(cur)
    return parts


def _arc_obj(o, arc, cls):
    c, r, a0, sw = arc
    return {"c": cls["swing"], "L": o["L"], "k": "arc", "_g": "swing",
            "ctr": [round(c[0], 3), round(c[1], 3)], "r": round(r, 3),
            "a0": round(a0, 3), "sw": round(sw, 3)}


def _arc_ends(arc):
    c, r, a0, sw = arc
    return [(c[0] + r * math.cos(math.radians(a)), c[1] + r * math.sin(math.radians(a)))
            for a in (a0, a0 + sw)]


def swings(objs, cls):
    """Solid swings, also when glued to the leaf / closing line as one pie shape."""
    out, found = [], []
    for o in objs:
        if o["_g"] not in ("detail", "pattern") or o["k"] not in ("line", "poly") or len(o["p"]) < 5:
            out.append(o)
            continue
        p = o["p"] + ([o["p"][0]] if o["k"] == "poly" else [])
        parts = _split_corners(p)
        arcs = [(q, as_arc({"k": "line", "p": q})) for q in parts]
        if not any(a for _, a in arcs):
            out.append(o)
            continue
        for q, arc in arcs:
            if arc:
                out.append(_arc_obj(o, arc, cls))
                found.append((arc[0], arc[1], _arc_ends(arc)))
            elif len(q) >= 2:
                n = dict(o)
                n["k"], n["p"] = "line", q
                out.append(n)
    return out, found


# ---------------------------------------------------------------- 3b. dashed swings
def dashed_swings(objs, cls, max_piece=9.0, max_gap=7.0, roles=("detail", "pattern"), rmin=12):
    """Door swings drawn dashed: chain short pieces that bend gently along a circle."""
    cand, rest, originals, in_arc = [], [], {}, set()
    for o in objs:
        p = o["p"] if o["k"] == "line" else None
        if p and o["_g"] in roles and _length(p) <= 2 * max_piece:
            parts = _split_corners(p)
            if all(_d(q[0], q[-1]) <= max_piece for q in parts):
                added = 0
                for q in parts:
                    if _d(q[0], q[-1]) >= 0.3:
                        n = dict(o)
                        n["p"] = q
                        n["_orig"] = id(o)
                        originals[id(o)] = o
                        cand.append(n)
                        added += 1
                if added or len(parts) > 1 or _d(p[0], p[-1]) >= 0.3:
                    continue                    # (scraps under 0.3 in are dropped, as before)
        rest.append(o)
    grid = defaultdict(list)
    for i, o in enumerate(cand):
        for p in (o["p"][0], o["p"][-1]):
            grid[(int(p[0] // max_gap), int(p[1] // max_gap))].append(i)
    used = [False] * len(cand)

    def step(cls_, tip, u):
        gx, gy = int(tip[0] // max_gap), int(tip[1] // max_gap)
        best = None
        for cx in (gx - 1, gx, gx + 1):
            for cy in (gy - 1, gy, gy + 1):
                for j in grid[(cx, cy)]:
                    o = cand[j]
                    if used[j] or o["c"] != cls_:
                        continue
                    a, b = o["p"][0], o["p"][-1]
                    near, far = (a, b) if _d(a, tip) < _d(b, tip) else (b, a)
                    g = _d(near, tip)
                    if not 0.2 < g < max_gap:
                        continue
                    w = ((near[0] - tip[0]) / g, (near[1] - tip[1]) / g)
                    L = _d(near, far)
                    v = ((far[0] - near[0]) / L, (far[1] - near[1]) / L)
                    # keep going forward and bend at most ~40 deg per step
                    if w[0] * u[0] + w[1] * u[1] < 0.6 or v[0] * u[0] + v[1] * u[1] < 0.75:
                        continue
                    if not best or g < best[0]:
                        best = (g, j, near, far, v)
        return best

    found = []
    for i in range(len(cand)):
        if used[i]:
            continue
        o = cand[i]
        used[i] = True
        a, b = o["p"][0], o["p"][-1]
        L = _d(a, b)
        members, pts = [i], list(o["p"])
        for sign in (1, -1):
            tip, prev = (pts[-1], pts[-2]) if sign == 1 else (pts[0], pts[1])
            Lp = _d(tip, prev)
            u = ((tip[0] - prev[0]) / Lp, (tip[1] - prev[1]) / Lp) if Lp else None
            while u:
                hit = step(o["c"], tip, u)
                if not hit:
                    break
                g, j, near, far, v = hit
                used[j] = True
                members.append(j)
                seg = cand[j]["p"] if _d(cand[j]["p"][0], near) < 0.01 else cand[j]["p"][::-1]
                pts = pts + seg if sign == 1 else seg[::-1] + pts
                tip, u = far, v
        arc = len(members) >= 3 and as_arc({"k": "line", "p": pts}, rmin=rmin, tol=0.8)
        if not arc:
            rest += [cand[m] for m in members]
            continue
        rest.append(_arc_obj(o, arc, cls))
        found.append((arc[0], arc[1], _arc_ends(arc)))
        for m in members:
            in_arc.add(cand[m]["_orig"])
    # split pieces whose original object took no part in an arc go back whole
    out, seen = [], set()
    for o in rest:
        org = o.get("_orig")
        if org is None:
            out.append(o)
        elif org in in_arc:
            out.append(o)
        elif org not in seen:
            seen.add(org)
            out.append(originals[org])
    return out, found


# ---------------------------------------------------------------- 4. leaves
def _obox(p):
    """(width, length) of points measured along their longest segment."""
    best, u = 0, None
    for a, b in zip(p, p[1:] + p[:1]):
        L = _d(a, b)
        if L > best:
            best, u = L, ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
    if not u:
        return None
    al = [q[0] * u[0] + q[1] * u[1] for q in p]
    ac = [q[0] * -u[1] + q[1] * u[0] for q in p]
    return max(ac) - min(ac), max(al) - min(al)


def leaves(objs, found, cls):
    """Door leaves: small shapes (any pen) running from a swing's hinge to one of the arc's
    ends, 0.8-1.25 r long and at most 3.5 in thick (dashed leaves: plain lines)."""
    grid = defaultdict(list)
    for c, r, ends in found:
        grid[(int(c[0] // 24), int(c[1] // 24))].append((c, r, ends))
    n = 0
    for o in objs:
        if o["_g"] not in ("detail", "wall", "ovhd") or o["k"] not in ("line", "poly") or len(o["p"]) > 6:
            continue
        p = o["p"]
        box = _obox(p)
        if not box or not (0.5 <= box[0] <= 3.5 or (len(p) == 2 and o["_g"] in ("ovhd", "detail"))):
            continue
        hit = False
        for v in p:
            gx, gy = int(v[0] // 24), int(v[1] // 24)
            for cx in (gx - 1, gx, gx + 1):
                for cy in (gy - 1, gy, gy + 1):
                    for c, r, ends in grid[(cx, cy)]:
                        if _d(v, c) < 4 and 0.8 * r <= box[1] <= 1.25 * r and \
                                any(_d(q, e) < 4 for q in p for e in ends):
                            hit = True
        if hit:
            o["c"], o["_g"] = cls["door"], "door"
            n += 1
    return n


def _segs(o):
    p = o["p"] + ([o["p"][0]] if o["k"] == "poly" else [])
    return [(a, b) for a, b in zip(p, p[1:]) if _d(a, b) > 0.5]

def _dir(a, b):
    L = _d(a, b)
    if L < 1e-9: return (1.0, 0.0), 0.0
    return ((b[0]-a[0])/L, (b[1]-a[1])/L), L

class SegIndex:
    """Grid of long-ish wall segments for parallel/offset lookups."""
    def __init__(self, segs, cell=24):
        self.cell, self.g, self.s = cell, defaultdict(list), segs
        for i, (a, b, _) in enumerate(segs):
            x0, x1 = sorted((a[0], b[0])); y0, y1 = sorted((a[1], b[1]))
            for cx in range(int(x0//cell)-1, int(x1//cell)+2):
                for cy in range(int(y0//cell)-1, int(y1//cell)+2):
                    self.g[(cx, cy)].append(i)
    def near(self, p):
        c = self.cell
        return set(self.g.get((int(p[0]//c), int(p[1]//c)), []))

def _rel(a, u, q):
    """q relative to the line through a along u: (along, across)."""
    w = (q[0]-a[0], q[1]-a[1]); return w[0]*u[0]+w[1]*u[1], w[0]*-u[1]+w[1]*u[0]

def wall_index(objs):
    segs = []
    for i, o in enumerate(objs):
        if o["_g"] == "wall" and o["k"] in ("line", "poly"):
            for a, b in _segs(o):
                if _d(a, b) >= 3: segs.append((a, b, i))
    return SegIndex(segs)

def _axis(o):
    """(a, b, u, L, width) of a thin shape measured along its longest segment."""
    p = o["p"]
    best, u = 0, None
    for q0, q1 in zip(p, p[1:] + p[:1]):
        L = _d(q0, q1)
        if L > best: best, u = L, ((q1[0]-q0[0])/L, (q1[1]-q0[1])/L)
    if not u: return None
    al = [q[0]*u[0]+q[1]*u[1] for q in p]; ac = [q[0]*-u[1]+q[1]*u[0] for q in p]
    lo, hi, mc = min(al), max(al), (min(ac)+max(ac))/2
    pt = lambda t: (t*u[0] - mc*u[1], t*u[1] + mc*u[0])
    return pt(lo), pt(hi), u, hi-lo, max(ac)-min(ac)

def is_glass(o, wi, band_min=8.0, reach=16.0):
    """A thin straight piece (line or sliver <= 3.5 in) spanning a gap in a thick wall:
    wall faces parallel to it on both sides (within reach), at least band_min apart,
    ending near both of its ends."""
    if o["k"] not in ("line", "poly") or len(o["p"]) > 6: return False
    ax = _axis(o)
    if not ax: return False
    a, b, u, L, wid = ax
    if L < 12 or wid > 3.5: return False
    for end, q in ((0, a), (1, b)):
        found = []
        for j in wi.near(q):
            s0, s1, _ = wi.s[j]; v, Ls = _dir(s0, s1)
            if Ls < 1 or abs(u[0]*v[1]-u[1]*v[0]) > 0.05: continue      # not parallel (~3 deg)
            al0, ac0 = _rel(a, u, s0); al1, ac1 = _rel(a, u, s1)
            if abs(ac0-ac1) > 0.5 or abs(ac0) > reach: continue
            lo, hi = min(al0, al1), max(al0, al1)
            if end == 0 and abs(hi) < 6 and lo < -1: found.append(ac0)
            if end == 1 and abs(lo - L) < 6 and hi > L + 1: found.append(ac0)
        if not found or max(found) - min(found) < band_min or max(found) < 0.5 or min(found) > -0.5:
            return False
    return True


def _size(o):
    xs = [p[0] for p in o["p"]]; ys = [p[1] for p in o["p"]]
    return max(max(xs)-min(xs), max(ys)-min(ys))


def minor_pens(objs, small=14.0, share=0.75, min_count=5):
    """Wall pens that mostly draw small shapes (frames, drains, posts' caps) rather than wall
    faces. Their small pieces are frames/fixtures and their long pieces outlines."""
    st = defaultdict(lambda: [0, 0])
    for o in objs:
        if o["_g"] == "wall" and o["k"] in ("line", "poly"):
            s = st[o.get("_w")]; s[0] += 1; s[1] += _size(o) < small
    main = max(st, key=lambda w: st[w][0]) if st else None        # the busiest pen is never minor
    return {w: (n, k) for w, (n, k) in st.items()}, \
           {w for w, (n, k) in st.items() if w != main and n >= min_count and k / n >= share}


def extra_roles(objs, cls):
    """6. glazing, glazing frames, outlines (minor wall pen), millwork. Roles the profile
    does not name are skipped."""
    import sys
    R = sys.modules[__name__]
    has = lambda role: bool(cls.get(role))
    wi = wall_index(objs)
    n = {"glaz": 0, "frame": 0, "walo": 0, "mlwk": 0}
    glass_pts = []
    for o in objs:
        if has("glaz") and o["_g"] in ("detail", "pattern") and is_glass(o, wi):
            o["_g"], o["c"] = "glaz", cls["glaz"]; n["glaz"] += 1
            glass_pts += o["p"]
    gp = SegIndex([(p, p, 0) for p in glass_pts], 24) if glass_pts else None
    pen_stats, minor = minor_pens(objs)
    for o in objs:
        if not (has("walo") or has("frame")): break                    # profile without new roles
        if o["_g"] != "wall" or o["k"] not in ("line", "poly") or o.get("_w") not in minor: continue
        size = _size(o)
        if size < 14:
            if has("frame") and gp and any(_d(p, gp.s[j][0]) < 8 for p in o["p"] for j in gp.near(p)):
                o["_g"], o["c"] = "frame", cls["frame"]; n["frame"] += 1   # jamb / mullion at glass
            else:
                o["_g"], o["c"] = "detail", cls["detail"]                    # drains and the like
        elif size >= 24 and has("walo"):
            o["_g"], o["c"] = "walo", cls["walo"]; n["walo"] += 1          # parapets, low walls
    # millwork: thin-pen shapes 18-26 in deep and 42+ in long (counters, vanities, wardrobes)
    for o in objs:
        if not has("mlwk") or o["_g"] != "detail" or o["k"] not in ("line", "poly") or len(o["p"]) > 8:
            continue
        box = R._obox(o["p"])
        if box and 18 <= box[0] <= 26 and box[1] >= 42:
            o["_g"], o["c"] = "mlwk", cls["mlwk"]; n["mlwk"] += 1
    n["wall_pens"] = {str(w): "%d small of %d" % (k, t) for w, (t, k) in pen_stats.items()}
    n["minor_pens"] = sorted(minor)
    return n


# ---------------------------------------------------------------- 0. dimensions
DIM_TEXT = re.compile(r"""^\d+'\s*-?\s*\d+(\s+\d+/\d+)?"?(\s*\[[A-Z .]+\])?$|^\d+(\s+\d+/\d+)?"$""")


def _straight_ends(o, tol=0.3):
    p = o["p"]
    a, b = p[0], p[-1]
    L = _d(a, b)
    if L < 1: return None
    for q in p[1:-1]:
        if abs((b[0]-a[0])*(a[1]-q[1]) - (a[0]-q[0])*(b[1]-a[1])) / L > tol: return None
    return a, b, L

def _dsize(o):
    xs = [p[0] for p in o["p"]]; ys = [p[1] for p in o["p"]]
    return max(max(xs)-min(xs), max(ys)-min(ys))

def find_dims(objs):
    """Indexes of objects that belong to dimension strings: the dimension texts, the line each
    sits beside, and the ticks and extension lines anywhere along those lines. Walls are never
    touched."""
    texts = [i for i, o in enumerate(objs)
             if o["k"] == "text" and o.get("_bb") and DIM_TEXT.match(o["s"].strip())]
    if not texts:
        return set()
    cell = 48.0
    grid = defaultdict(set)
    for i, o in enumerate(objs):                      # index every cell a shape's box covers
        if o["k"] in ("line", "poly") and o["_g"] != "wall":
            xs = [p[0] for p in o["p"]]; ys = [p[1] for p in o["p"]]
            for cx in range(int(min(xs)//cell), int(max(xs)//cell) + 1):
                for cy in range(int(min(ys)//cell), int(max(ys)//cell) + 1):
                    grid[(cx, cy)].add(i)

    def near_box(x0, y0, x1, y1):
        out = set()
        for cx in range(int(x0//cell), int(x1//cell) + 1):
            for cy in range(int(y0//cell), int(y1//cell) + 1):
                out |= grid.get((cx, cy), set())
        return out

    drop, dimlines = set(texts), {}
    for t in texts:
        o = objs[t]; x0, y0, x1, y1 = o["_bb"]
        u = o.get("_dir") or [1, 0]
        c = ((x0+x1)/2, (y0+y1)/2)
        h = max(4.0, min(x1-x0, y1-y0))               # text height in drawing units
        best = None
        for j in near_box(c[0]-2*h, c[1]-2*h, c[0]+2*h, c[1]+2*h):
            s = _straight_ends(objs[j])
            if not s: continue
            a, b, L = s
            v = ((b[0]-a[0])/L, (b[1]-a[1])/L)
            if abs(u[0]*v[1]-u[1]*v[0]) > 0.05: continue                  # not along the text
            w = (c[0]-a[0], c[1]-a[1])
            along = w[0]*v[0]+w[1]*v[1]; off = abs(w[0]*-v[1]+w[1]*v[0])
            if -h <= along <= L+h and off <= 1.6*h and (best is None or off < best[0]):
                best = (off, j)
        if best:
            j = best[1]
            drop.add(j)
            dimlines[j] = max(dimlines.get(j, 0), h)
    for j, h in dimlines.items():                     # ticks + extension lines along the line
        a, b, L = _straight_ends(objs[j])
        v = ((b[0]-a[0])/L, (b[1]-a[1])/L)
        xs = (a[0], b[0]); ys = (a[1], b[1])
        for k in near_box(min(xs)-2*h, min(ys)-2*h, max(xs)+2*h, max(ys)+2*h):
            if k in drop: continue
            o = objs[k]
            def on_line(q, tol):
                w = (q[0]-a[0], q[1]-a[1])
                along = w[0]*v[0]+w[1]*v[1]; off = abs(w[0]*-v[1]+w[1]*v[0])
                return off <= tol and -1.5*h <= along <= L+1.5*h
            if _dsize(o) <= 1.5*h:                                         # a tick or arrow
                cx = sum(p[0] for p in o["p"])/len(o["p"]); cy = sum(p[1] for p in o["p"])/len(o["p"])
                if on_line((cx, cy), 0.8*h):
                    drop.add(k)
                continue
            s = _straight_ends(o)
            if not s: continue
            p0, p1, Lk = s
            w = ((p1[0]-p0[0])/Lk, (p1[1]-p0[1])/Lk)
            if abs(w[0]*v[0]+w[1]*v[1]) > 0.05 or Lk > 25*h: continue    # extension lines only
            # it crosses or touches the dimension line
            d0 = (p0[0]-a[0])*-v[1] + (p0[1]-a[1])*v[0]
            d1 = (p1[0]-a[0])*-v[1] + (p1[1]-a[1])*v[0]
            if (d0 <= 0.5*h and d1 >= -0.5*h) or (d1 <= 0.5*h and d0 >= -0.5*h):
                along = (p0[0]-a[0])*v[0] + (p0[1]-a[1])*v[1]
                if -1.5*h <= along <= L+1.5*h:
                    drop.add(k)
    return drop


def refine(objs, cls, keep_dims=False, wall_shapes=True):
    """cls: role -> class name for one phase (needs 'door', 'swing', 'ovhd')."""
    before = len(objs)
    dim_idx = find_dims(objs)
    if keep_dims:
        if cls.get("dims"):
            for i in dim_idx:
                objs[i]["c"], objs[i]["_g"] = cls["dims"], "dims"
        n_dims = 0
    else:
        objs = [o for i, o in enumerate(objs) if i not in dim_idx]
        n_dims = len(dim_idx)
    objs = join(objs)
    joined = len(objs)
    objs, found = swings(objs, cls)                  # solid swings first
    objs, found2 = dashed_swings(objs, cls)          # then dashed swings
    # second pass (v0.7): longer dashes and wider gaps, and swings drawn in a wall pen
    # (AutoCAD sets: 0.48 pen, ~12 in dashes at 1/8"); only full-size doors (r >= 24 in), so
    # curved dashed lines in showers and stairs stay as they are
    objs, found3 = dashed_swings(objs, cls, max_piece=14.0, max_gap=9.0,
                                  roles=("detail", "pattern", "wall"), rmin=24)
    found2 = found2 + found3
    objs = dashes(objs)                              # then straight dashed rows
    for o in objs:
        if o["_g"] == "ovhd":
            o["c"] = cls["ovhd"]
    dashed = sum(1 for o in objs if o.get("_dash"))
    nleaf = leaves(objs, found + found2, cls)
    more = extra_roles(objs, cls)
    for o in objs:
        o.pop("_dash", None)
        o.pop("_orig", None)
    wstats = {}
    if wall_shapes:
        import importlib, walls as _walls
        importlib.reload(_walls)
        objs, wstats = _walls.wall_shapes(objs, cls)
    stats = {"objects_before": before, "dimension_pieces_left_out": n_dims, "after_join": joined, "after_dashes": len(objs),
             "dashed_lines": dashed, "door_swings_solid": len(found),
             "door_swings_dashed": len(found2), "door_leaves": nleaf,
             "glazing": more["glaz"], "glazing_frames": more["frame"], "outlines": more["walo"],
             "millwork": more["mlwk"], "minor_wall_pens": more["minor_pens"]}
    stats.update(wstats)
    return objs, stats
