"""
Wall shapes -> wall centrelines with thickness  (connector tool, v0.1, 2026-12-10)
=================================================================================

Input: the closed wall shapes made by walls.py / image_plan.py (polygons, holes allowed,
any angle). Output: straight wall pieces {a, b, t}: centreline end points and thickness,
in document units, joined at corners and T's so Vectorworks walls can be built from them.

How:
1. Every pair of outline edges that face each other (parallel within 3 deg, opposite
   directions, 2-36 in apart, with the strip between them inside the shape) gives a wall
   piece over the length where both faces run: centreline halfway, thickness = the gap.
2. Pieces on the same line with the same thickness that touch or overlap are merged.
3. Ends are joined: an end that stops near another piece's centreline (within that piece's
   half thickness + this piece's half thickness) is extended or trimmed to meet it, so
   corners and T's meet at the centrelines (what Vectorworks needs to join walls).
4. Check: the pieces, drawn at their thickness, are compared with the shapes; covered
   share and leftovers are reported.
"""
import math

from shapely.geometry import LineString, Polygon, Point
from shapely.ops import unary_union

MIN_T, MAX_T = 2.0, 36.0
STANDARD_T = (4.5, 6.0, 8.0, 12.0)     # common wall thicknesses (in); measured ones snap to these


def snap_t(t, standard=STANDARD_T, tol=2.0):
    """Measured thickness -> the nearest standard one when within tol; very thin pieces
    (finish layers drawn as separate faces) become the thinnest standard; anything else is
    rounded to the inch."""
    if t < standard[0]:
        return standard[0]
    best = min(standard, key=lambda s: abs(s - t))
    return best if abs(best - t) <= tol else float(round(t))


def _edges(poly):
    rings = [list(poly.exterior.coords)] + [list(r.coords) for r in poly.interiors]
    out = []
    for r in rings:
        for i in range(len(r) - 1):
            a, b = r[i], r[i + 1]
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            if L >= 3.0:
                out.append((a, b, L))
    return out


def _unit(a, b):
    L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1e-9
    return ((b[0] - a[0]) / L, (b[1] - a[1]) / L)


def pieces_from_shape(poly, min_t=MIN_T, max_t=MAX_T, min_len=4.0):
    E = _edges(poly)
    inner = poly.buffer(0.3)
    out = []
    for i in range(len(E)):
        a1, b1, L1 = E[i]
        u = _unit(a1, b1)
        for j in range(i + 1, len(E)):
            a2, b2, L2 = E[j]
            v = _unit(a2, b2)
            dot = u[0] * v[0] + u[1] * v[1]
            if dot > -math.cos(math.radians(3)) and dot < math.cos(math.radians(3)):
                continue                          # not parallel
            # distance between the two lines (measured from edge 2 to line 1)
            n = (-u[1], u[0])
            d2a = (a2[0] - a1[0]) * n[0] + (a2[1] - a1[1]) * n[1]
            d2b = (b2[0] - a1[0]) * n[0] + (b2[1] - a1[1]) * n[1]
            t = abs((d2a + d2b) / 2)
            if t < min_t or t > max_t:
                continue
            # overlap along u
            s1 = (0.0, L1)
            p = sorted(((a2[0] - a1[0]) * u[0] + (a2[1] - a1[1]) * u[1],
                        (b2[0] - a1[0]) * u[0] + (b2[1] - a1[1]) * u[1]))
            lo, hi = max(s1[0], p[0]), min(s1[1], p[1])
            if hi - lo < min_len:
                continue
            off = (d2a + d2b) / 4                  # halfway to edge 2
            c0 = (a1[0] + u[0] * lo + n[0] * off, a1[1] + u[1] * lo + n[1] * off)
            c1 = (a1[0] + u[0] * hi + n[0] * off, a1[1] + u[1] * hi + n[1] * off)
            strip = LineString([c0, c1]).buffer(t / 2 - 0.25, cap_style=2)
            if not inner.contains(strip):
                continue                          # the gap is not wall (a room, a notch)
            out.append({"a": c0, "b": c1, "t": round(t, 2)})
    return out


def _merge(pcs, ang_tol=2.0, off_tol=2.0, t_tol=0.1, gap=1.5):
    """Merge pieces on one line with the same thickness that touch or overlap."""
    pcs = [dict(p) for p in pcs]
    changed = True
    while changed:
        changed = False
        for i in range(len(pcs)):
            for j in range(i + 1, len(pcs)):
                p, q = pcs[i], pcs[j]
                if abs(p["t"] - q["t"]) > t_tol:
                    continue
                u = _unit(p["a"], p["b"])
                v = _unit(q["a"], q["b"])
                if abs(u[0] * v[1] - u[1] * v[0]) > math.sin(math.radians(ang_tol)):
                    continue
                n = (-u[1], u[0])
                if max(abs((q[k][0] - p["a"][0]) * n[0] + (q[k][1] - p["a"][1]) * n[1]) for k in ("a", "b")) > off_tol:
                    continue
                s = lambda pt: (pt[0] - p["a"][0]) * u[0] + (pt[1] - p["a"][1]) * u[1]
                ps = sorted((s(p["a"]), s(p["b"])))
                qs = sorted((s(q["a"]), s(q["b"])))
                if qs[0] > ps[1] + gap or ps[0] > qs[1] + gap:
                    continue
                lo, hi = min(ps[0], qs[0]), max(ps[1], qs[1])
                L1 = math.hypot(p["b"][0] - p["a"][0], p["b"][1] - p["a"][1])
                L2 = math.hypot(q["b"][0] - q["a"][0], q["b"][1] - q["a"][1])
                t = (p["t"] * L1 + q["t"] * L2) / (L1 + L2)
                qoff = ((q["a"][0] - p["a"][0]) * n[0] + (q["a"][1] - p["a"][1]) * n[1] +
                        (q["b"][0] - p["a"][0]) * n[0] + (q["b"][1] - p["a"][1]) * n[1]) / 2
                shift = qoff * L2 / (L1 + L2)    # length-weighted centreline between the two
                a0 = (p["a"][0] + n[0] * shift, p["a"][1] + n[1] * shift)
                pcs[i] = {"a": (a0[0] + u[0] * lo, a0[1] + u[1] * lo), "b": (a0[0] + u[0] * hi, a0[1] + u[1] * hi),
                          "t": round(t, 2)}
                pcs.pop(j)
                changed = True
                break
            if changed:
                break
    return pcs


def _bridge_t(pcs, max_gap=16.0, ang_tol=2.0, off_tol=2.0, t_tol=0.1):
    """T-junctions (2.12.1): where a wall stops against another, the face of the through wall
    is broken, so it is found as two pieces on one line with a small gap where the stem
    arrives. Close that gap (so _merge makes one wall and join() makes a real T) when the two
    pieces have the same thickness, the gap is at most max_gap, and a third, crossing piece
    ends inside the gap. Gaps with no wall arriving (door openings) are left open.
    Returns pieces and the number of gaps closed."""
    pcs = [dict(p) for p in pcs]
    closed = 0
    for i in range(len(pcs)):
        for j in range(len(pcs)):
            if i == j:
                continue
            p, q = pcs[i], pcs[j]
            if abs(p["t"] - q["t"]) > t_tol:
                continue
            u = _unit(p["a"], p["b"])
            v = _unit(q["a"], q["b"])
            if abs(u[0] * v[1] - u[1] * v[0]) > math.sin(math.radians(ang_tol)):
                continue
            n = (-u[1], u[0])
            if max(abs((q[k][0] - p["a"][0]) * n[0] + (q[k][1] - p["a"][1]) * n[1]) for k in ("a", "b")) > off_tol:
                continue
            s = lambda pt: (pt[0] - p["a"][0]) * u[0] + (pt[1] - p["a"][1]) * u[1]
            ps = sorted((s(p["a"]), s(p["b"])))
            qs = sorted((s(q["a"]), s(q["b"])))
            if 0 < qs[0] - ps[1] <= max_gap:              # q lies after p along p's direction
                g0, g1, target = ps[1], qs[0], qs[0]
            elif 0 < ps[0] - qs[1] <= max_gap:            # q lies before p
                g0, g1, target = qs[1], ps[0], qs[1]
            else:
                continue
            stem = False
            for k, r in enumerate(pcs):
                if k in (i, j):
                    continue
                w = _unit(r["a"], r["b"])
                if abs(u[0] * w[1] - u[1] * w[0]) < math.sin(math.radians(20)):
                    continue                              # parallel: not a stem
                for e in ("a", "b"):
                    pt = r[e]
                    d = abs((pt[0] - p["a"][0]) * n[0] + (pt[1] - p["a"][1]) * n[1])
                    if g0 - 1.0 <= s(pt) <= g1 + 1.0 and d <= p["t"] / 2 + r["t"] / 2 + 2.0:
                        stem = True
                        break
                if stem:
                    break
            if not stem:
                continue
            # move p's end next to the gap onto q's near end: they now touch and _merge joins them
            near = g0 if target == g1 else g1
            end = "a" if abs(s(p["a"]) - near) < abs(s(p["b"]) - near) else "b"
            pcs[i][end] = (p["a"][0] + u[0] * target, p["a"][1] + u[1] * target)
            closed += 1
    return pcs, closed


def _plen(p):
    return math.hypot(p["b"][0] - p["a"][0], p["b"][1] - p["a"][1])


def _drop_contained(pcs, share=0.6):
    """A wall is longer than it is thick: drop 'rungs' (pieces shorter than their thickness,
    made by small jogs facing each other inside a wall), then drop a piece when most of it
    (share) lies inside a longer piece (the same wall found twice)."""
    pcs = [p for p in pcs if _plen(p) >= p["t"]]
    pcs.sort(key=lambda p: -_plen(p) * p["t"])
    keep, rects = [], []
    for p in pcs:
        r = LineString([p["a"], p["b"]]).buffer(p["t"] / 2, cap_style=2)
        if any(r.intersection(q).area > share * r.area for q in rects):
            continue
        keep.append(p)
        rects.append(r.buffer(0.3))
    return keep


def _line_x(p, q):
    (x1, y1), (x2, y2) = p["a"], p["b"]
    (x3, y3), (x4, y4) = q["a"], q["b"]
    den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(den) < 1e-9:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den
    return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))


def join(pcs, extra=1.0):
    """Extend or trim each end to the centreline of the piece it runs into, so corners and
    T's meet on the centrelines. Returns pieces and the number of joined ends."""
    joined = 0
    for i, p in enumerate(pcs):
        for end in ("a", "b"):
            e = p[end]
            best = None
            for j, q in enumerate(pcs):
                if i == j:
                    continue
                u = _unit(p["a"], p["b"])
                v = _unit(q["a"], q["b"])
                if abs(u[0] * v[1] - u[1] * v[0]) < math.sin(math.radians(20)):
                    continue                      # parallel: not a corner
                x = _line_x(p, q)
                if not x:
                    continue
                dist_end = math.hypot(x[0] - e[0], x[1] - e[1])
                if dist_end > q["t"] / 2 + p["t"] / 2 + extra:
                    continue
                # the meeting point must lie on q (within its length + p's half thickness)
                qs = LineString([q["a"], q["b"]])
                if qs.distance(Point(x)) > p["t"] / 2 + extra:
                    continue
                if best is None or dist_end < best[0]:
                    best = (dist_end, x, j)
            if best:
                other = p["b"] if end == "a" else p["a"]
                if math.hypot(best[1][0] - other[0], best[1][1] - other[1]) >= 2.0:
                    p[end] = best[1]
                    joined += 1
                    p.setdefault("joins", []).append([end, best[2]])
    return pcs, joined


def wall_lines(shapes):
    """shapes: list of shapely Polygons (or [ring, *holes] point lists).
    Returns (pieces, report)."""
    polys = []
    for s in shapes:
        if isinstance(s, Polygon):
            polys.append(s)
        else:
            polys.append(Polygon(s[0], s[1:]))
    allp = []
    for pg in polys:
        if not pg.is_valid:
            pg = pg.buffer(0)
        allp += pieces_from_shape(pg)
    for p in allp:
        p["measured_t"] = p["t"]
        p["t"] = snap_t(p["t"])
    allp = _merge(allp)
    allp = _drop_contained(allp)
    allp = [p for p in allp if math.hypot(p["b"][0] - p["a"][0], p["b"][1] - p["a"][1]) >= 4.0]
    allp, n_bridged = _bridge_t(allp)
    if n_bridged:
        allp = _merge(allp)
    allp, nj = join(allp)
    for i, p in enumerate(allp):              # L (meets the other's end) or T (meets its side)
        js = []
        for end, j in p.get("joins", []):
            q = allp[j]
            pt = p[end]
            near_end = min(math.hypot(pt[0] - q["a"][0], pt[1] - q["a"][1]),
                           math.hypot(pt[0] - q["b"][0], pt[1] - q["b"][1]))
            js.append([end, j, "L" if near_end <= q["t"] / 2 + p["t"] / 2 + 1.0 else "T"])
        if js:
            p["joins"] = js
        p["id"] = i
    shapes_u = unary_union(polys)
    built = unary_union([LineString([p["a"], p["b"]]).buffer(p["t"] / 2, cap_style=2) for p in allp]) if allp else None
    cov = (built.intersection(shapes_u).area / shapes_u.area) if built else 0.0
    over = (built.difference(shapes_u.buffer(0.5)).area / shapes_u.area) if built else 0.0
    th = {}
    for p in allp:
        k = round(p["t"] * 2) / 2
        th[k] = th.get(k, 0) + 1
    rep = {"wall_pieces": len(allp), "ends_joined": nj, "t_gaps_closed": n_bridged,
           "T_joins": sum(1 for p in allp for js in p.get("joins", []) if js[2] == "T"),
           "total_length_ft": round(sum(math.hypot(p["b"][0] - p["a"][0], p["b"][1] - p["a"][1]) for p in allp) / 12, 1),
           "thickness_in": dict(sorted(th.items())),
           "shape_area_covered": round(cov, 3), "drawn_outside_shapes": round(over, 3)}
    for p in allp:
        p["a"] = [round(p["a"][0], 3), round(p["a"][1], 3)]
        p["b"] = [round(p["b"][0], 3), round(p["b"][1], 3)]
    return allp, rep


def to_walls(objs, wall_cls, height=None, keep_rest=True):
    """Replace the wall shapes in a trace (objects marked _ws) by real-wall objects
    {k: 'wall', a, b, t, id, joins}. Parts of the shapes no wall piece covers stay as closed
    shapes (keep_rest), so nothing traced is lost. Returns (objs, report)."""
    shapes = [o for o in objs if o.get("_ws")]
    if not shapes:
        return objs, {"wall_pieces": 0, "note": "no wall shapes"}
    L = shapes[0].get("L")
    pcs, rep = wall_lines([[o["p"]] + o.get("holes", []) for o in shapes])
    out = [o for o in objs if not o.get("_ws")]
    for p in pcs:
        w = {"c": wall_cls, "L": L, "k": "wall", "_g": "wall", "a": p["a"], "b": p["b"], "t": p["t"], "id": p["id"]}
        if p.get("joins"):
            w["joins"] = p["joins"]
        if height:
            w["h"] = height
        out.append(w)
    rest_n = 0
    if keep_rest:
        built = unary_union([LineString([p["a"], p["b"]]).buffer(p["t"] / 2 + 0.25, cap_style=2) for p in pcs]) if pcs else None
        for o in shapes:
            pg = Polygon(o["p"], o.get("holes", []))
            if not pg.is_valid:
                pg = pg.buffer(0)
            rest = pg.difference(built) if built is not None else pg
            for g in getattr(rest, "geoms", [rest]):
                if g.geom_type != "Polygon" or g.area < 30 or g.buffer(-1.0).is_empty:
                    continue
                q = {"c": wall_cls, "L": L, "k": "poly", "_g": "wall",
                     "p": [[round(x, 3), round(y, 3)] for x, y in list(g.exterior.coords)[:-1]]}
                if g.interiors:
                    q["holes"] = [[[round(x, 3), round(y, 3)] for x, y in list(h.coords)[:-1]] for h in g.interiors]
                out.append(q)
                rest_n += 1
    rep["wall_shape_parts_kept"] = rest_n
    return out, rep
