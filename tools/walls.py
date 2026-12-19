"""
Wall shapes for the PDF import (v0.7, 2026-11-24).

Turns loose wall lines into closed wall shapes: one polygon per connected run of wall
(an L or T corner is one shape; a wall stops at door and window openings). Hatch lines
inside the walls are left out. Needs shapely; without it the step is skipped.

How: every wall line is split where lines cross, then the closed areas between them are
found (like the paint-bucket tool). Areas no thicker than `max_thick` are wall; touching
wall areas are merged into one shape. Small square-ish closed shapes drawn on their own
(columns, tags, grid bubbles) are not wall. Closed shapes that touch nothing else and are
not thin (an elevator car, a piece of equipment) are left out of the search.
"""
try:
    import shapely
    from shapely.geometry import LineString, Polygon
    from shapely.ops import unary_union, polygonize
    from shapely.strtree import STRtree
    HAVE_SHAPELY = True
except Exception:                       # pragma: no cover
    HAVE_SHAPELY = False


def _geom(o):
    p = o["p"]
    if o["k"] == "poly" and len(p) >= 3:
        return LineString(list(p) + [p[0]])
    return LineString(p) if len(p) >= 2 else None


def _aspect(g):
    r = g.minimum_rotated_rectangle
    xs = list(r.exterior.coords)
    a = LineString(xs[0:2]).length
    b = LineString(xs[1:3]).length
    lo, hi = sorted((a, b))
    return (hi / lo if lo > 1e-6 else 99.0), hi


def wall_shapes(objs, cls, max_thick=26.0, grid=0.25, pattern_roles=("pattern",)):
    """objs: refined objects. Returns (objs, stats). Wall lines that became part of a wall
    shape are replaced by the shape; hatch inside the shapes is dropped."""
    if not HAVE_SHAPELY:
        return objs, {"wall_shapes": 0, "wall_shapes_note": "shapely not installed - skipped"}
    W = [i for i, o in enumerate(objs) if o.get("_g") == "wall" and o["k"] in ("line", "poly")
         and len(o.get("p", [])) >= 2]
    if not W:
        return objs, {"wall_shapes": 0}
    geoms = {i: _geom(objs[i]) for i in W}
    geoms = {i: g for i, g in geoms.items() if g is not None and g.length > 0}
    ids = list(geoms)
    tree = STRtree([geoms[i] for i in ids])

    # closed shapes drawn on their own that are small and square-ish (columns, tags,
    # grid bubbles) are never wall, nor is anything inside them
    compact = []
    for i in ids:
        o = objs[i]
        if o["k"] != "poly" or len(o["p"]) < 3:
            continue
        pg = Polygon(o["p"])
        if not pg.is_valid or pg.area <= 0:
            continue
        asp, size = _aspect(pg)
        if asp < 1.6 and size <= 40:
            compact.append(pg)
    skip = set()

    net = [geoms[i] for i in ids if i not in skip]
    # snap each line to a 1/4 in grid first, in a fixed order, so the result never depends on
    # the order the pieces arrive in
    net = sorted(net, key=lambda g: g.wkb)
    net = shapely.set_precision(unary_union(net), grid)
    faces = [f for f in polygonize(net) if f.area > 30]
    ctree = STRtree(compact) if compact else None

    def in_compact_object(f):
        if not ctree:
            return False
        return any(compact[m].buffer(0.5).contains(f) for m in ctree.query(f))

    wall_faces = [f for f in faces
                  if f.buffer(-max_thick / 2).is_empty and not in_compact_object(f)]
    # a closed ring of "wall" floating inside another wall's hole without touching anything
    # is an object in a shaft (an elevator car), not a wall
    holes = [Polygon(h) for f in wall_faces for h in f.interiors]
    if holes:
        merged0 = unary_union([f.buffer(0.3) for f in wall_faces])
        parts0 = list(merged0.geoms) if merged0.geom_type == "MultiPolygon" else [merged0]
        floating = [p for p in parts0 if any(h.buffer(0.5).contains(p) and Polygon(p.exterior).area >= 0.5 * h.area
                                              for h in holes)]
        if floating:
            wall_faces = [f for f in wall_faces if not any(p.contains(f) for p in floating)]
    if not wall_faces:
        return objs, {"wall_shapes": 0}
    merged = unary_union(wall_faces)      # faces share exact edges, so they merge cleanly
    runs = list(merged.geoms) if merged.geom_type == "MultiPolygon" else [merged]
    runs = [r.simplify(0.05) for r in runs if r.area > 30]

    # wall lines on the edges of the shapes are replaced; what is left of a line stays
    edges = unary_union([r.boundary for r in runs]).buffer(0.35)
    inside = unary_union(runs).buffer(0.5)
    drop, keep_parts = set(), {}
    for i in ids:
        g = geoms[i]
        rest = g.difference(edges)
        if rest.length < 1.0:
            drop.add(i)
        elif rest.length < g.length - 1.0:
            parts = [p for p in getattr(rest, "geoms", [rest]) if p.length >= 1.0]
            keep_parts[i] = parts
    # hatch / pattern lines inside the walls
    hatch = 0
    for i, o in enumerate(objs):
        if o.get("_g") in pattern_roles and o["k"] in ("line", "poly") and len(o.get("p", [])) >= 2:
            g = _geom(o)
            if g is not None and inside.contains(g):
                drop.add(i)
                hatch += 1

    out = []
    wall_cls = cls["wall"]
    L = objs[W[0]].get("L")
    for i, o in enumerate(objs):
        if i in drop:
            continue
        if i in keep_parts:
            for part in keep_parts[i]:
                q = dict(o)
                q["k"] = "line"
                q["p"] = [[round(x, 3), round(y, 3)] for x, y in part.coords]
                out.append(q)
            continue
        out.append(o)
    w0 = objs[W[0]]
    for r in runs:
        ring = list(r.exterior.coords)[:-1]
        o = {"c": wall_cls, "L": L, "k": "poly", "_g": "wall", "_ws": True, "_w": w0.get("_w"), "_s": 0.0, "_f": None,
             "p": [[round(x, 3), round(y, 3)] for x, y in ring]}
        if r.interiors:
            o["holes"] = [[[round(x, 3), round(y, 3)] for x, y in list(h.coords)[:-1]] for h in r.interiors]
        out.append(o)
    stats = {"wall_shapes": len(runs), "wall_lines_replaced": len(drop) - hatch,
             "wall_lines_trimmed": len(keep_parts), "hatch_in_walls_left_out": hatch}
    return out, stats
