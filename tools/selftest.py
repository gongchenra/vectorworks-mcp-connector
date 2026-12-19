"""
Regression test for the connector's import tools  (v1.1, 2026-12-18)
=====================================================================

Runs the PDF and image importers on a fixed list of test plans and compares the result
(object counts by class and the clean-up counts) with the answers saved the last time
everything was checked by eye. Any difference means a code change altered the output:
look at it before trusting the update. Nothing is drawn; Vectorworks is not needed.

Test plans and answers are private (they point at real drawings):
  private/regression_cases.json    [{"name", "kind": "pdf"|"image", "path", ...options}]
  private/regression_answers.json  written by record=True
Without private files, tools/tests/cases.json (empty example) is used.

The live part (drawing, run IDs, revert, file guard, refusals) is in vw_mcp_server.vw_selftest.
"""
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PRIVATE = os.path.join(ROOT, "private")
CASES = [os.path.join(PRIVATE, "regression_cases.json"), os.path.join(HERE, "tests", "cases.json")]
ANSWERS = os.path.join(PRIVATE, "regression_answers.json")

KEEP_REFINE = ("objects_before", "dimension_pieces_left_out", "after_join", "door_swings_solid",
               "door_swings_dashed", "door_leaves", "dashed_lines", "glazing", "glazing_frames",
               "outlines", "millwork", "wall_shapes", "hatch_in_walls_left_out")


def load_cases():
    for p in CASES:
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f), p
    return [], None


def run_case(c):
    import importlib
    import pdf_vectors as pv
    import image_plan as ip
    importlib.reload(pv)
    importlib.reload(ip)
    path = os.path.expanduser(c["path"])
    t0 = time.time()
    if c["kind"] == "pdf":
        objs, info = pv.extract(path, c.get("scale", '1/8"'), c.get("page", 1), None, c.get("phase", "EX"),
                                (0, 0), c.get("clip"), profile=c.get("profile"),
                                real_walls=c.get("real_walls", False))
        out = {"objects": len(objs), "by_class": info.get("by_class", {}),
               "refine": {k: v for k, v in (info.get("refine") or {}).items() if k in KEEP_REFINE}}
        if (info.get("refine") or {}).get("real_walls"):
            out["real_walls"] = info["refine"]["real_walls"]
    else:
        objs, info, _, shapes, _ = ip.trace(path, c.get("width", ""), c.get("depth", ""), c.get("in_per_px", 0),
                                            c.get("refs"), c.get("page", 1), c.get("phase", "EX"), None,
                                            (0, 0), c.get("clip"), c.get("wall_color", "auto"), True,
                                            c.get("items"), c.get("profile"), c.get("real_walls", False))
        out = {"objects": len(objs), "by_class": info.get("by_class", {}),
               "wall_shapes": info.get("wall_shapes"), "overall": info.get("overall"),
               "in_per_px": [round(float(v), 4) for v in info.get("in_per_px", [])]}
        if info.get("real_walls"):
            out["real_walls"] = info["real_walls"]
    out["secs"] = round(time.time() - t0, 1)
    # same form as the saved answers file (JSON turns number keys such as 4.5 into "4.5")
    return json.loads(json.dumps(out))


def _diff(a, b, pre=""):
    d = []
    for k in sorted(set(a) | set(b)):
        if k == "secs":
            continue
        va, vb = a.get(k), b.get(k)
        if isinstance(va, dict) and isinstance(vb, dict):
            d += _diff(va, vb, pre + k + ".")
        elif va != vb:
            d.append("%s%s: expected %s, now %s" % (pre, k, va, vb))
    return d


def run(record=False, only=None):
    cases, src = load_cases()
    if not cases:
        return {"error": "no test cases: add private/regression_cases.json"}
    answers = {}
    if os.path.exists(ANSWERS):
        with open(ANSWERS, encoding="utf-8") as f:
            answers = json.load(f)
    rows, now = [], {}
    for c in cases:
        if only and c["name"] not in only:
            continue
        try:
            r = run_case(c)
        except Exception as e:
            rows.append({"case": c["name"], "status": "ERROR", "detail": str(e)[:200]})
            continue
        now[c["name"]] = r
        if record:
            rows.append({"case": c["name"], "status": "RECORDED", "objects": r["objects"], "secs": r["secs"]})
        elif c["name"] not in answers:
            rows.append({"case": c["name"], "status": "NO ANSWER YET", "objects": r["objects"]})
        else:
            d = _diff(answers[c["name"]], r)
            rows.append({"case": c["name"], "status": "PASS" if not d else "CHANGED",
                         "secs": r["secs"], **({"differences": d[:12]} if d else {})})
    if record:
        answers.update(now)
        os.makedirs(PRIVATE, exist_ok=True)
        with open(ANSWERS, "w", encoding="utf-8") as f:
            json.dump(answers, f, indent=1)
    ok = all(r["status"] in ("PASS", "RECORDED") for r in rows)
    return {"all_pass": ok, "cases_file": src, "results": rows}
