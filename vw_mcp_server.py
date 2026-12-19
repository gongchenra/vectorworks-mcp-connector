# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=1.2,<2", "pyobjc-framework-Quartz>=10; sys_platform == 'darwin'",
#                 "pymupdf>=1.24", "pillow>=10", "shapely>=2",
#                 "opencv-python-headless>=4.8"]
# ///
"""
vectorworks-mcp-connector - MCP server (runs on the Mac, launched by Claude)  -  v2.13.0

Sends tool calls to Vectorworks. Two ways:
  direct    (default) AppleScript "run Python script" imports vw_listener.py inside
            Vectorworks and runs one command. Nothing to start, and Vectorworks
            stays usable between commands.
  listener  the old v1 loop (Start MCP Listener). Used automatically while it runs.
Set VW_MCP_MODE=direct or VW_MCP_MODE=listener to force one.

Tools
  vw_ping            listener + document status, version check
  run_python         run Python inside Vectorworks (helpers preloaded)
  vw_inspect         file, layers, selection, units, objects by class; detail="full" adds
                     the class list, object types and the class-style check (2.13)
  vw_inspect_object  every readable fact and record field of the selected object(s) (2.13)
  vw_api_help        check Vectorworks function names and read their official docs (2.13)
  vw_diff            what the user changed since Claude last looked (2.1)
  vw_import_pdf      vector PDF plan -> classed linework: preview, then draw (2.2)
  vw_draw_trace      draw a trace JSON in the classes it names (test=True draws then deletes)
  vw_screenshot      picture of the Vectorworks window (works even when the listener is off)
  vw_zoom            pan/zoom to an area (or a layer) and return a screenshot
  (2.13: vw_document_info, vw_list_objects and vw_class_check merged into vw_inspect;
   vw_stop_listener removed - direct mode has no listener; Cancel stops an old one)
"""

import json
import os
import re
import socket
import subprocess
import tempfile
import time

from mcp.server.fastmcp import FastMCP, Image

HOST = "127.0.0.1"
PORT = int(os.environ.get("VW_MCP_PORT", "7400"))
SERVER_VERSION = "2.13.0"
MODE = os.environ.get("VW_MCP_MODE", "auto")  # auto | direct | listener
HERE = os.path.dirname(os.path.abspath(__file__))
LOCK_FILE = os.path.expanduser("~/.vw_mcp_listening")
REQ_DIR = os.path.join(tempfile.gettempdir(), "vw_mcp")
# How direct mode enters Vectorworks:
#   vectorscript (default) "run VectorScript" -> PythonExecute, the same context a palette
#                script gets. "run Python script" crashed VW on geometry calls (2026-11-16).
#   python       "run Python script" straight in (read-only calls only, crash-prone).
VIA = os.environ.get("VW_MCP_DIRECT_VIA", "vectorscript")

mcp = FastMCP("vectorworks")

NOT_RUNNING = (
    "Vectorworks listener is not running (listener mode). Either unset VW_MCP_MODE to "
    "use direct mode, or in Vectorworks open the 'Claude MCP' script palette and "
    "double-click 'Start MCP Listener', then retry."
)
VW_NOT_OPEN = "Vectorworks 20xx is not open. Ask the user to open it with the drawing, then retry."
NO_PERMISSION = (
    "macOS blocked Claude from controlling Vectorworks. Allow it under System Settings > "
    "Privacy & Security > Automation > Claude > Vectorworks, then retry."
)
DROPPED = (
    "Vectorworks closed the connection before answering. Either the listener was "
    "stopped (Cancel button, idle timeout or stop file) or Vectorworks crashed while "
    "running the command. Check Vectorworks, then restart the listener if needed. "
    "Do not resend the same command without checking - it may have caused the crash."
)


def _listener_running() -> bool:
    return os.path.exists(LOCK_FILE)


def _send(msg: dict, timeout: float) -> dict:
    if MODE == "listener" or (MODE == "auto" and _listener_running()):
        resp = _send_listener(msg, timeout)
        if MODE == "auto" and resp.get("error") == NOT_RUNNING:
            try:
                os.remove(LOCK_FILE)  # stale lock from a crashed listener
            except OSError:
                pass
            return _send_direct(msg, timeout)
        return resp
    return _send_direct(msg, timeout)


def _vw_app():
    if os.environ.get("VW_MCP_APP"):
        return os.environ["VW_MCP_APP"]
    try:
        out = subprocess.run(["ps", "-axo", "comm"], capture_output=True, text=True,
                             timeout=10).stdout
    except Exception:
        return None
    names = sorted(set(re.findall(r"/(Vectorworks 20\d\d)\.app/", out)))
    return names[-1] if names else None


# Runs inside Vectorworks. Imports vw_listener.py once per Vectorworks session and
# re-imports it when the file changes, so `state` survives between commands.
RUNNER = r"""
import sys, os, importlib
_d = %(dir)r
if _d not in sys.path:
    sys.path.insert(0, _d)
import vw_listener as _L
_m = os.path.getmtime(_L.__file__)
if getattr(_L, "_vw_mcp_mtime", None) not in (None, _m):
    _L = importlib.reload(_L)
_L._vw_mcp_mtime = _m
_L._direct(%(req)r)
"""

APPLESCRIPT = """on run argv
  with timeout of (item 2 of argv as integer) seconds
    tell application "%s"
      %s (item 1 of argv)
    end tell
  end timeout
end run"""

VS_WRAPPER = ("PROCEDURE VWMCP; BEGIN PythonBeginContext; "
              "PythonExecute('exec(open(\"%s\", encoding=\"utf-8\").read())'); "
              "PythonEndContext; END; RUN(VWMCP);")


def _send_direct(msg: dict, timeout: float) -> dict:
    app = _vw_app()
    if not app:
        return {"ok": False, "error": VW_NOT_OPEN}
    os.makedirs(REQ_DIR, exist_ok=True)
    req = os.path.join(REQ_DIR, "req_%d_%d.json" % (os.getpid(), time.time_ns()))
    out = req + ".out"
    with open(req, "w", encoding="utf-8") as f:
        json.dump(msg, f)
    code = RUNNER % {"dir": HERE, "req": req}
    py = req[:-5] + ".py"
    if VIA == "python":
        cmd, arg = "run Python script", code
    else:
        with open(py, "w", encoding="utf-8") as f:
            f.write(code)
        cmd, arg = "run VectorScript", VS_WRAPPER % py
    try:
        p = subprocess.run(["osascript", "-e", APPLESCRIPT % (app.replace('"', ""), cmd), arg,
                            str(int(timeout))],
                           capture_output=True, text=True, timeout=timeout + 15)
        err = (p.stderr or "").strip()
        if os.path.exists(out):
            with open(out, encoding="utf-8") as f:
                return json.load(f)
        if "-1743" in err:
            return {"ok": False, "error": NO_PERMISSION}
        if "-1712" in err:
            return {"ok": False, "error": f"Timed out after {timeout}s waiting for {app}. The "
                                          "command may still be running there, or a dialog "
                                          "is open in Vectorworks."}
        if "-600" in err or "-609" in err:
            return {"ok": False, "error": VW_NOT_OPEN}
        return {"ok": False, "error": f"{app} ran the command but sent nothing back. "
                                      f"osascript said: {err or 'nothing'}. If Vectorworks "
                                      "crashed or shows an error, check it before resending."}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Timed out after {timeout}s waiting for {app}. "
                                      "Vectorworks may be busy or showing a dialog."}
    finally:
        for f in (req, out, py):
            try:
                os.remove(f)
            except OSError:
                pass


def _send_listener(msg: dict, timeout: float) -> dict:
    try:
        with socket.create_connection((HOST, PORT), timeout=5) as s:
            s.settimeout(timeout)
            s.sendall((json.dumps(msg) + "\n").encode("utf-8"))
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except socket.timeout:
        return {"ok": False, "error": f"Timed out after {timeout}s waiting for Vectorworks. "
                                      "The command may still be running there."}
    except (ConnectionRefusedError, OSError):
        return {"ok": False, "error": NOT_RUNNING}
    if not buf:
        return {"ok": False, "error": DROPPED}
    return json.loads(buf.split(b"\n", 1)[0])


def _fmt(resp: dict) -> str:
    parts = []
    if not resp.get("ok"):
        parts.append("ERROR:\n" + str(resp.get("error", "unknown error")))
    if resp.get("stdout"):
        parts.append("stdout:\n" + resp["stdout"])
    if resp.get("result") is not None:
        parts.append("result:\n" + json.dumps(resp["result"], indent=2, default=str))
    if resp.get("run"):
        parts.append("run:\n" + json.dumps(resp["run"], default=str))
    return "\n\n".join(parts) or "OK (no output)"


def _py(code: str, timeout: float = 120, redraw: bool = False, tool: str = "") -> str:
    return _fmt(_send({"cmd": "run_python", "code": code, "redraw": redraw, "tool": tool},
                      timeout=timeout))


@mcp.tool()
def vw_ping() -> str:
    """Check that Vectorworks is reachable; returns listener/server versions and the open document."""
    resp = _send({"cmd": "ping", "tool": "vw_ping"}, timeout=20)
    if resp.get("ok") and isinstance(resp.get("result"), dict):
        r = resp["result"]
        r["server"] = SERVER_VERSION
        r.setdefault("mode", "listener")
        if r["mode"] == "direct":
            r["direct_via"] = VIA
        else:
            r["note"] = ("The old v1 listener is running and keeps Vectorworks busy. To stop it, "
                         "click Cancel in its box in Vectorworks (or touch ~/.vw_mcp_stop).")
        if r.get("listener") != SERVER_VERSION:
            r["warning"] = (f"Listener {r.get('listener')} and server {SERVER_VERSION} differ. "
                            "Update vw_listener.py in ~/Documents/VectorworksMCP and restart the listener.")
    return _fmt(resp)


@mcp.tool()
def run_python(code: str, timeout_s: int = 120, redraw: bool = True,
               keep_context: bool = False, file: str = "") -> str:
    """Run Python code inside the open Vectorworks 2026 document.

    The Vectorworks API is available as `vs` (e.g. vs.Rect, vs.ForEachObject,
    vs.GetFName). print() output is returned. Assign to `result` to return a
    value (JSON-serialisable preferred). A dict named `state` persists between
    calls while the listener is running. The whole call is one undo step in
    Vectorworks. Set redraw=False to skip the screen refresh.

    Preloaded helpers (listener 1.2+):
      draw_in(cls, layer, make)   draw with make() on layer in class, attributes by class
      by_class(h)                 make h take all attributes from its class
      find_in_box(x0,y0,x1,y1, layer=None, tol=0, inside=True) -> handles
      list_objects(layer=None)    {class: {total, types}}
      class_check(layer=None)     pen weight / line type mismatches vs class
      draw_trace(path, test=False, only=None)
      zoom_to(x0,y0,x1,y1, fill=0.5, ppi=None)   zoom_layer(layer, fill=0.6)
      diff(layer=None, update=True)  snapshot()   (see vw_diff)
      inspect_object(h)           type, class, layer, size, plug-in, every record field (2.13)
    The user's active layer and class are restored after the call unless
    keep_context=True. Code using API calls known to crash Vectorworks
    (e.g. GetVPLayerVisibility, UndoOff) is refused.

    Safety (2.9): file = the file name this call is meant for (e.g. "blank test file.vwx");
    if another file is open, nothing runs. Without it, the call is refused when the user
    switched files since Claude's last command - check with the user, then pass file=.
    Every object the call adds is stamped with a run id (see vw_runs), and the Edit menu
    names the undo step (the Mac Edit menu does not show the name). Tested 2026-12-03:
    one Cmd-Z undid TWO back-to-back Claude commands - Vectorworks merges them - so use
    vw_runs(revert=...) to take back one command, not Cmd-Z.
    """
    return _fmt(_send({"cmd": "run_python", "code": code, "redraw": redraw,
                       "keep_context": keep_context, "tool": "run_python",
                       "guard": True, "file": file}, timeout=timeout_s))


INSPECT_BODY = r"""
layers = []
h = vs.FLayer()
while h:
    layers.append(vs.GetLName(h)); h = vs.NextLayer(h)
sel = []
vs.ForEachObject(lambda o: sel.append(o), "((SEL=TRUE))")
objs = list_objects(_layer)
result = {
    "file": vs.GetFPathName(),
    "active_layer": vs.GetLName(vs.ActLayer()),
    "active_class": vs.ActiveClass(),
    "layers": layers,
    "class_count": vs.ClassNum(),
    "selected_objects": len(sel),
    "scope": _layer or "whole file",
    "objects_total": sum(v["total"] for v in objs.values()),
}
if _layer and not vs.GetLayerByName(_layer):
    result["warning"] = "No layer named %r in this file." % _layer
try:
    u = vs.GetUnits()
    result["units"] = {"upi": u[3], "name": u[4]}
except Exception as e:
    result["units"] = "unavailable: %s" % e
if _full:
    result["classes"] = [vs.ClassList(i) for i in range(1, vs.ClassNum() + 1)][:300]
    result["objects_by_class"] = objs
    result["class_check"] = class_check(_layer)
else:
    result["objects_by_class"] = {c: v["total"] for c, v in objs.items()}
"""


@mcp.tool()
def vw_inspect(layer: str = "", detail: str = "short") -> str:
    """Read the open file (changes nothing). Use this for any "what is in the file" question.

    detail="short" (default): file, active layer and class, all layer names, number of
    classes, how many objects are selected, units, and object counts by class.
    detail="full": also the full class list (up to 300), object types per class, and the
    class-style check - objects whose pen weight or line type differ from their class
    (text, plug-ins, viewports and worksheets skipped).
    layer = limit the object counts and the check to one layer (empty = whole file).
    For one selected object's details and record fields use vw_inspect_object.
    """
    d = detail.strip().lower()
    if d not in ("short", "full"):
        return "ERROR: detail must be short or full"
    code = "_layer = %r or None\n_full = %r\n" % (layer, d == "full") + INSPECT_BODY
    return _py(code, timeout=90, redraw=False, tool="vw_inspect")


@mcp.tool()
def vw_inspect_object(limit: int = 3, max_value: int = 200) -> str:
    """Everything readable about the selected object(s) in Vectorworks (changes nothing).

    For each selected object (first `limit`): type, class, layer, name, bounding box,
    symbol name, text, the plug-in name (door, window, title block, wall style ...) and
    every record attached with every field name and current value. Use it to learn the
    real field names of doors, windows and title blocks before setting them in a script.
    Ask the user to select the object first. Values longer than max_value are cut.
    """
    code = ("sel = []\n"
            "vs.ForEachObject(lambda o: sel.append(o), '((SEL=TRUE))')\n"
            "result = {'file': vs.GetFName(), 'selected': len(sel),\n"
            "          'objects': [inspect_object(h, %d) for h in sel[:%d]]}\n"
            "if not sel:\n"
            "    result['note'] = 'Nothing is selected. Ask the user to select the object in Vectorworks.'\n"
            "elif len(sel) > %d:\n"
            "    result['note'] = 'Showing the first %d of %%d selected.' %% len(sel)\n"
            % (max(20, max_value), max(1, limit), max(1, limit), max(1, limit)))
    return _py(code, timeout=90, redraw=False, tool="vw_inspect_object")


API_DOC_URL = ("https://raw.githubusercontent.com/Vectorworks/developer-scripting/main/"
               "Function%20Reference/Functions/{}.md")
API_CACHE = os.path.join(HERE, "cache", "api_docs")


def _api_doc(name: str, max_chars: int) -> str:
    """Official reference page for one function (cached on disk), cut before the examples."""
    os.makedirs(API_CACHE, exist_ok=True)
    path = os.path.join(API_CACHE, name + ".md")
    if not os.path.exists(path):
        try:
            p = subprocess.run(["curl", "-sfL", "-m", "15", API_DOC_URL.format(name)],
                               capture_output=True, text=True, timeout=20)
        except Exception as e:
            return "(could not download the reference page: %s)" % e
        if p.returncode == 22 or (p.returncode == 0 and not p.stdout.strip()):
            return "(no page for %s in the official function reference)" % name
        if p.returncode != 0:
            return "(could not download the reference page; curl exit %d - offline?)" % p.returncode
        with open(path, "w", encoding="utf-8") as f:
            f.write(p.stdout)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    cut = text.find("## Examples")
    if cut > 0:
        text = text[:cut]
    if len(text) > max_chars:
        text = text[:max_chars] + "\n...(cut)"
    return text.strip() + "\nSource: " + API_DOC_URL.format(name).replace(
        "raw.githubusercontent.com/Vectorworks/developer-scripting/main",
        "github.com/Vectorworks/developer-scripting/blob/main")


API_CHECK_CODE = r"""
import difflib
_all = sorted(n for n in dir(vs) if not n.startswith("_"))
_low = {n.lower(): n for n in _all}
result = {"vs_functions": len(_all), "names": {}}
for n in _names:
    real = n if hasattr(vs, n) else _low.get(n.lower())
    r = {"exists": bool(real)}
    if real and real != n:
        r["correct_spelling"] = real
    if not real:
        r["did_you_mean"] = difflib.get_close_matches(n, _all, 6, 0.6)
    result["names"][n] = r
if _words:
    hits = [n for n in _all if all(w in n.lower() for w in _words)]
    result["search"] = {"words": _words, "matches": hits[:60], "total": len(hits)}
"""


@mcp.tool()
def vw_api_help(names: str = "", search: str = "", docs: bool = True, max_chars: int = 2500) -> str:
    """Check Vectorworks Python function names before using them, and read their official docs.

    names  = one or more function names, comma-separated (e.g. "GetRField, SetRField";
             "vs." is optional). For each: does it exist in this Vectorworks (exact
             spelling, or the correct capitalisation), close matches if not, and the
             official reference page (signature, parameters, remarks; examples left out).
    search = words that must all appear in a function name (e.g. "record field",
             "viewport layer"), to find the right function. Lists up to 60.
    docs=False skips the reference pages. Pages are downloaded once from the official
    Vectorworks developer-scripting reference on GitHub and kept in cache/api_docs.
    Use this whenever unsure of a function's name or arguments - do not guess.
    """
    want = [n.strip().removeprefix("vs.") for n in names.split(",") if n.strip()][:5]
    words = [w.lower() for w in search.split() if w.strip()]
    if not want and not words:
        return "ERROR: give names=... and/or search=..."
    code = "_names = %r\n_words = %r\n" % (want, words) + API_CHECK_CODE
    resp = _send({"cmd": "run_python", "code": code, "redraw": False, "tool": "vw_api_help"},
                 timeout=60)
    out = [_fmt(resp)]
    if not resp.get("ok"):
        out.append("(Vectorworks could not be asked, so the names were not checked there.)")
    if docs and want:
        found = ((resp.get("result") or {}).get("names") or {}) if resp.get("ok") else {}
        for n in want:
            info = found.get(n, {})
            if found and not info.get("exists"):
                continue
            real = info.get("correct_spelling") or n
            out.append("=== %s ===\n%s" % (real, _api_doc(real, max_chars)))
    return "\n\n".join(out)


@mcp.tool()
def vw_diff(layer: str = "", update: bool = True, reset: bool = False) -> str:
    """What the user changed in the drawing since Claude last looked: objects added, deleted,
    moved, resized, re-classed, moved to another layer, pen restyled, text edited.

    Call it at the start of a turn before changing anything. Claude's own commands are
    folded in automatically, so only the user's edits show. The first call on a file just takes
    a baseline. layer filters the report (empty = whole file). update=False reports without
    making now the new baseline. reset=True takes a fresh baseline and reports nothing.
    Big files (over 20,000 objects): Claude's commands are not tracked separately, so the
    report includes Claude's own changes ("large_file", "claude_commands_since"), and a
    whole-file diff takes a few seconds - prefer layer="..." for the layer being worked on.
    """
    if reset:
        return _py("result = snapshot()", timeout=120, tool="vw_diff")
    return _py("result = diff(%r or None, update=%r)" % (layer, update), timeout=120,
               tool="vw_diff")


@mcp.tool()
def vw_import_pdf(path: str, scale: str, page: int = 1, layer: str = "",
                  phase: str = "EX", origin_x: float = 0, origin_y: float = 0,
                  clip: str = "", draw: bool = False, profile: str = "", file: str = "",
                  preview: bool = True, real_walls: bool = False, wall_height: str = ""):
    """Import the linework of a CAD-exported (vector) PDF plan as classed geometry.

    preview=True (default, 2.11): draw=True puts it on "CLAUDE PREVIEW - <layer>"; after the
    user approves, vw_preview("apply") moves it onto the real layer (or "discard").
    real_walls=True (2.12, test): the wall shapes become real Vectorworks walls (centreline +
    thickness, joined at corners and T's) in the wall class; parts no wall covers stay as
    shapes. wall_height e.g. "9'-0\"" (empty = Vectorworks default). The result's
    "real_walls" gives pieces, joins, total length, thicknesses and the share covered.

    Step 1, draw=False (default): extracts and returns counts + a preview image; nothing
    is drawn. Show the user the preview. Step 2, draw=True: draws it on `layer` as one
    undo step and deselects it.

    path   PDF on this Mac (e.g. ~/Documents/plans/plan.pdf)
    scale  drawing scale: '1/8"', '1/8"=1\'-0"', '1:50' ...  Ask the user if unknown; check
           the result's tread_check (stair treads should read about 10-11 in).
    layer  design layer to draw on; empty = the config's default_layer, else the active layer.
    phase  EX (existing), CN (new) or DE (demo) - picks the profile's class set.
    profile  class-name profile (tools/profiles/, private/profiles/); empty = the config's
           class_profile, else 'ncs' (US National CAD Standard names). The result's
           "profile" says which was used.
    origin_x/origin_y  where the plan's lower-left corner goes, in document units.
    clip   optional "x0,y0,x1,y1" fractions (0-1) of the unrotated page to limit the plan
           area; by default the property line, else the wall extents.
    Scans and image files have no vectors: use vw_import_image.
    Roles (v0.7): heavy black = wall, thin black = detail (fixtures, appliances), grey and
    hatches = pattern, small dark fills = col, text = text. Then: dimension strings are left
    out; door swings (solid or dashed, also long dashes in a wall pen) -> single true arcs
    (swing) with their leaves (door); dashed rows -> ovhd; glass in wall gaps -> glaz/frame;
    millwork -> mlwk; wall lines -> closed wall shapes, one per connected run, with the hatch
    inside them left out. The profile names the class for each role. Result "refine" shows
    the counts. For plans that are only a picture use vw_import_image.
    """
    import sys as _sys
    tools = os.path.join(HERE, "tools")
    if tools not in _sys.path:
        _sys.path.insert(0, tools)
    import importlib
    import refine as _rf
    import pdf_vectors as pv
    importlib.reload(_rf)          # pick up tool updates without restarting Claude
    pv = importlib.reload(pv)
    pdf = os.path.expanduser(path)
    if not os.path.exists(pdf):
        return f"ERROR: no such file: {pdf}"
    try:
        pages = pv.page_info(pdf)
        box = [float(v) for v in clip.split(",")] if clip.strip() else None
        objs, info = pv.extract(pdf, scale, page, layer or None, phase, (origin_x, origin_y), box,
                                profile=profile or None, real_walls=real_walls,
                                wall_height=_ftin(wall_height))
    except Exception as e:
        return f"ERROR reading the PDF: {e}"
    info["tread_check_in"] = pv.check_scale(objs)
    pinfo = pages[page - 1] if 0 < page <= len(pages) else {}
    if pinfo.get("images") and pinfo.get("paths", 0) < 50:
        info["warning"] = "This page is mostly images (a scan?) - there is little vector linework."
    if not draw:
        vec = [q["page"] for q in pages if q["paths"] >= 1000 and not q["images"]]
        runs, start = [], None
        for i, n in enumerate(vec):
            if start is None:
                start = n
            if i == len(vec) - 1 or vec[i + 1] != n + 1:
                runs.append(f"{start}-{n}" if n != start else str(n))
                start = None
        info["pages"] = {"total": len(pages), "vector_plan_pages": ", ".join(runs) or "none",
                         "this_page": pinfo}
        info["next"] = "Nothing drawn. Call again with draw=True to draw it."
        png = os.path.join(REQ_DIR, "pdf_preview_%d.png" % time.time_ns())
        os.makedirs(REQ_DIR, exist_ok=True)
        pv.preview(objs, png)
        return [json.dumps(info, indent=1), Image(path=png)]
    os.makedirs(REQ_DIR, exist_ok=True)
    trace = os.path.join(REQ_DIR, "pdf_trace_%d.json" % time.time_ns())
    pv.write_trace(objs, trace)
    try:
        resp = _send({"cmd": "run_python", "redraw": True, "tool": "vw_import_pdf",
                      "guard": True, "file": file,
                      "code": "result = draw_trace(%r, create_classes=%r, preview=%r)\nvs.DSelectAll()" % (
                          trace, info.get("create_missing_classes", False), preview)},
                     timeout=900)
    finally:
        try:
            os.remove(trace)
        except OSError:
            pass
    return json.dumps(info, indent=1) + "\n\n" + _fmt(resp)


@mcp.tool()
def vw_import_image(path: str, width: str = "", depth: str = "", refs: str = "",
                    in_per_px: float = 0, items: str = "", crop: str = "", page: int = 1,
                    layer: str = "", phase: str = "EX", origin_x: float = 0, origin_y: float = 0,
                    clip: str = "", wall_color: str = "auto", straight: bool = True,
                    draw: bool = False, profile: str = "", file: str = "", preview: bool = True,
                    real_walls: bool = False, wall_height: str = ""):
    """Draft a plan from a picture (JPG/PNG/WEBP, screenshot, or a scanned PDF page).

    preview=True (default, 2.11): draw=True puts it on "CLAUDE PREVIEW - <layer>"; after the
    user approves, vw_preview("apply") moves it onto the real layer (or "discard").

    Walls are found by code: the wall fill colour is detected, each connected run of wall
    becomes one closed shape (holes kept), near-square edges are straightened and lined up.
    Doors, glass and other lines are read by Claude from zoomed crops and passed in `items`.

    real_walls=True (2.12, test): wall shapes become real Vectorworks walls, as in
    vw_import_pdf; wall_height e.g. "9'-0\"".

    Steps:
    1. Preview (draw=False): returns the walls found in red over the image with a pixel
       ruler, the colour used, scale and overall size. Nothing is drawn.
    2. crop="x0,y0,x1,y1" (image pixels): returns only a zoomed crop with red pixel ticks,
       to read door hinges, radii and glass lines precisely. Nothing is drawn.
    3. Call again with items, check the preview (doors blue, glass green), then draw=True
       (one undo step, deselected).

    Scale (one is needed): refs = JSON list of reference lengths in image pixels,
    [[x0,y0,x1,y1,"13'-6\""], ...] (a room between wall faces, a scale bar, an overall
    dimension); horizontal refs set the across scale, vertical ones the up-down scale.
    Or width / depth = overall size of the walls found (outside faces), e.g. "45'-6\"";
    or in_per_px. Check the result: compare a few labelled room sizes before drawing.
    items = JSON list, image pixel coordinates, directions up/down/left/right as seen:
      {"door": [hinge_x, hinge_y, radius_px, closed_dir, open_dir]}  e.g. [500,617,60,"up","left"]
      {"glass": [x0, y0, x1, y1, gap_px]}   two parallel glass lines gap_px apart (0 = one line)
      {"line": [x0, y0, x1, y1, role]}       role: door, detail, ovhd, pattern, ...
    layer/phase/profile/origin as in vw_import_pdf. clip = "x0,y0,x1,y1" fractions of the
    image to search for walls (leave out title blocks, key plans). wall_color "#rrggbb" if the
    auto pick is wrong. straight=False keeps the traced edges as found.
    """
    import sys as _sys
    tools = os.path.join(HERE, "tools")
    if tools not in _sys.path:
        _sys.path.insert(0, tools)
    import importlib
    import pdf_vectors as pv
    import image_plan as ip
    importlib.reload(pv)
    ip = importlib.reload(ip)
    src = os.path.expanduser(path)
    if not os.path.exists(src):
        return f"ERROR: no such file: {src}"
    os.makedirs(REQ_DIR, exist_ok=True)
    try:
        if crop.strip():
            im = ip.load_image(src, page)
            png = os.path.join(REQ_DIR, "img_crop_%d.png" % time.time_ns())
            info = ip.crop_image(im, [float(v) for v in crop.split(",")], png)
            info["image_px"] = [im.width, im.height]
            return [json.dumps(info, indent=1), Image(path=png)]
        box = [float(v) for v in clip.split(",")] if clip.strip() else None
        objs, info, im, shapes, ipx = ip.trace(
            src, width, depth, in_per_px, json.loads(refs) if refs.strip() else None, page, phase,
            layer or None, (origin_x, origin_y), box, wall_color, straight,
            json.loads(items) if items.strip() else None, profile or None, real_walls, _ftin(wall_height))
    except Exception as e:
        return f"ERROR: {e}"
    if not draw:
        png = os.path.join(REQ_DIR, "img_preview_%d.png" % time.time_ns())
        ip.preview(im, shapes, ipx, png)
        info["next"] = ("Nothing drawn. Check the red walls; read doors/glass with crop=...; "
                        "pass them in items; then draw=True.")
        return [json.dumps(info, indent=1), Image(path=png)]
    trace = os.path.join(REQ_DIR, "img_trace_%d.json" % time.time_ns())
    pv.write_trace(objs, trace)
    try:
        resp = _send({"cmd": "run_python", "redraw": True, "tool": "vw_import_image",
                      "guard": True, "file": file,
                      "code": "result = draw_trace(%r, create_classes=%r, preview=%r)\nvs.DSelectAll()" % (
                          trace, info.get("create_missing_classes", False), preview)},
                     timeout=600)
    finally:
        try:
            os.remove(trace)
        except OSError:
            pass
    return json.dumps(info, indent=1) + "\n\n" + _fmt(resp)


@mcp.tool()
def vw_draw_trace(path: str, test: bool = False, file: str = "", preview: bool = True) -> str:
    """Draw a trace JSON file (list of {c: class, L: layer, k: kind, ...} in document units) in the
    classes it names. An empty L means the active layer. test=True draws, counts, then deletes.
    file = the file name it is meant for (refused if another file is open).
    preview=True (default, 2.11): drawn on "CLAUDE PREVIEW - <layer>" first; show the user, then
    vw_preview("apply") or vw_preview("discard"). The result gives counts by class and the
    drawn extent (box and size in feet) - compare those numbers with the source."""
    return _fmt(_send({"cmd": "run_python", "code": "result = draw_trace(%r, test=%r, preview=%r)\nvs.DSelectAll()"
                       % (path, test, preview),
                       "redraw": True, "tool": "vw_draw_trace", "guard": True, "file": file}, timeout=300))


@mcp.tool()
def vw_preview(action: str = "status", layer: str = "", file: str = "") -> str:
    """What is waiting on Claude's preview layers, and apply or discard it.

    Drawing tools put new work on "CLAUDE PREVIEW - <target layer>" (same scale as the
    target). action:
      "status"  - list preview layers with object counts by class (changes nothing)
      "apply"   - after the user approves: move everything onto the real target layer(s),
                  classes unchanged, and remove the empty preview layers
      "discard" - delete what is on the preview layer(s) and the layers
    layer = one target layer name, or empty for all. Never apply without the user's OK.
    """
    a = action.strip().lower()
    if a not in ("status", "apply", "discard"):
        return "ERROR: action must be status, apply or discard"
    arg = repr(layer) if layer else "None"
    if a == "status":
        return _fmt(_send({"cmd": "run_python", "code": "result = {'file': vs.GetFName(), 'preview': preview_status()}",
                           "redraw": False, "tool": "vw_preview"}, timeout=120))
    fn = "preview_apply" if a == "apply" else "preview_discard"
    return _fmt(_send({"cmd": "run_python", "code": "result = {'file': vs.GetFName(), %r: %s(%s)}" % (a, fn, arg),
                       "redraw": True, "tool": "vw_preview", "guard": True, "file": file}, timeout=300))


@mcp.tool()
def vw_runs(revert: str = "", file: str = "") -> str:
    """List Claude's runs still in the open file, or remove one.

    Every object a drawing command adds carries a hidden record "Claude Run" (run id, tool,
    time). Without arguments: the runs present, newest first, with object counts and layers.
    revert="<run id>": deletes exactly that run's objects (one undo step), even after the
    user edited around them; objects the user re-classed or moved are still found. Confirm
    with the user before reverting. file = the file name it is meant for.
    """
    if revert.strip():
        code = "result = revert_run(%r)" % revert.strip()
        return _fmt(_send({"cmd": "run_python", "code": code, "redraw": True, "tool": "vw_runs",
                           "guard": True, "file": file}, timeout=300))
    return _fmt(_send({"cmd": "run_python", "code": "result = {'file': vs.GetFName(), 'runs': runs()}",
                       "redraw": False, "tool": "vw_runs"}, timeout=120))


@mcp.tool()
def vw_qa(energy_code_year: str = "") -> str:
    """Read-only QA of the open file's sheet set. Changes nothing.

    Checks: duplicate sheet numbers; every sheet has a title block whose number and title
    match the sheet layer; placeholder DOB/job numbers; sheet dates from another year than
    the plot date; fields that differ between sheets; duplicate or skipped page numbers in
    each set (sets are split by divider sheets like "----PLUMB----"); the sheet-index
    worksheet against the real sheets (missing, extra, title differences); text that refers
    to sheets not in this set (references to another job's drawings are listed as info);
    code editions cited and mixed years for the same code; drawing labels with a wrong sheet
    number, no title, a cut-off title or a repeated drawing number.
    Findings: fix (very likely wrong), check (worth a look), info. "at" is the position on
    that sheet layer (sheet inches) - zoom there to show it. energy_code_year: the current
    NYC energy code edition, if known; other years cited are then listed as fix.
    """
    code = ("import sys, os, importlib\n"
            "p = os.path.join(%r, 'tools')\n"
            "sys.path.insert(0, p) if p not in sys.path else None\n"
            "import qa_sheets\n"
            "importlib.reload(qa_sheets)\n"
            "result = qa_sheets.run(vs, %r or None)" % (HERE, energy_code_year.strip()))
    return _fmt(_send({"cmd": "run_python", "code": code, "redraw": False, "tool": "vw_qa"}, timeout=300))


def _ftin(s):
    """'9\'-0"' / '108' (inches) / '' -> inches or None."""
    s = (s or "").strip()
    if not s:
        return None
    import re as _re
    m = _re.match(r"^(\d+(?:\.\d+)?)\s*'\s*-?\s*(\d+(?:\.\d+)?)?\s*\"?$", s)
    if m:
        return float(m.group(1)) * 12 + float(m.group(2) or 0)
    return float(s.rstrip('"'))


SELFTEST_LAYER = "CLAUDE SELFTEST"
SELFTEST_TRACE = [
    {"c": "None", "L": SELFTEST_LAYER, "k": "poly", "p": [[0, 0], [120, 0], [120, 80], [0, 80]],
     "holes": [[[20, 20], [60, 20], [60, 60], [20, 60]]]},
    {"c": "None", "L": SELFTEST_LAYER, "k": "line", "p": [[0, -20], [120, -20]]},
    {"c": "None", "L": SELFTEST_LAYER, "k": "line", "p": [[0, -40], [40, -40], [40, -60]]},
    {"c": "None", "L": SELFTEST_LAYER, "k": "arc", "ctr": [160, 0], "r": 36, "a0": 0, "sw": 90},
]


@mcp.tool()
def vw_selftest(live: bool = False, record: bool = False, only: str = "", file: str = "") -> str:
    """Regression test: run after every connector update, before relying on it.

    Part 1 (always): runs the PDF and image importers on the saved test plans
    (private/regression_cases.json) and compares counts with the saved answers. PASS = same
    as last checked; CHANGED = the update altered the output (lists what) - look at it.
    record=True saves the current results as the new answers (only after checking them by
    eye). only = comma-separated case names.
    Part 2 (live=True, needs file=<open file name>): in that file, on a temporary layer
    "CLAUDE SELFTEST", draws a test trace (shape with a hole, lines, arc) and the text/arc
    helpers, then checks: everything arrived, the run is stamped and listed, revert removes
    exactly it, a wrong file name is refused, UndoOff is refused. The layer is removed again.
    Use a scratch file; nothing is left behind except the empty "Claude Run" record format.
    """
    import sys as _sys
    tools = os.path.join(HERE, "tools")
    if tools not in _sys.path:
        _sys.path.insert(0, tools)
    import importlib
    import selftest as st
    st = importlib.reload(st)
    report = {}
    names = [n.strip() for n in only.split(",") if n.strip()] or None
    try:
        report["imports"] = st.run(record=record, only=names)
    except Exception as e:
        report["imports"] = {"error": str(e)[:300]}
    if live:
        checks = []

        def chk(name, ok, detail=""):
            checks.append({"check": name, "ok": bool(ok), **({"detail": detail} if detail else {})})
        if not file:
            report["live"] = {"error": "live=True needs file=<the open file's name>"}
            return json.dumps(report, indent=1)
        os.makedirs(REQ_DIR, exist_ok=True)
        tpath = os.path.join(REQ_DIR, "selftest_trace.json")
        with open(tpath, "w", encoding="utf-8") as f:
            json.dump(SELFTEST_TRACE, f)
        code = ("vs.Layer(%r)\n"
                "r = draw_trace(%r)\n"
                "t = text(0, 140, 'SELFTEST 123', size=12, just=1)\n"
                "a = arc_bbox(260, 0, 24, 0, 180)\n"
                "(x0, y0), (x1, y1) = vs.GetBBox(a)\n"
                "kinds = []\n"
                "h = vs.FInLayer(vs.GetLayerByName(%r))\n"
                "while h:\n"
                "    kinds.append(vs.GetTypeN(h)); h = vs.NextObj(h)\n"
                "result = {'draw': r, 'arc_w': round(x1 - x0, 3), 'arc_h': round(y0 - y1, 3),\n"
                "          'text_size': vs.GetTextSize(t, 0), 'kinds': kinds}\n"
                "vs.DSelectAll()" % (SELFTEST_LAYER, tpath, SELFTEST_LAYER))
        r1 = _send({"cmd": "run_python", "code": code, "redraw": True, "tool": "vw_selftest",
                    "guard": True, "file": file}, timeout=120)
        if not r1.get("ok"):
            report["live"] = {"error": "drawing step failed: " + str(r1.get("error"))[:400]}
            return json.dumps(report, indent=1)
        res = r1.get("result") or {}
        d = res.get("draw") or {}
        n_trace = len(SELFTEST_TRACE)
        chk("trace drawn, all arrived", d.get("drawn") == n_trace and d.get("objects_added_to_file") == n_trace,
            "drawn %s, arrived %s" % (d.get("drawn"), d.get("objects_added_to_file")))
        chk("shape with a hole became one polyline", 21 in (res.get("kinds") or []), str(res.get("kinds")))
        chk("arc_bbox size", res.get("arc_w") == 48 and abs((res.get("arc_h") or 0) - 24) < 0.01,
            "%s x %s" % (res.get("arc_w"), res.get("arc_h")))
        chk("text() size forced", res.get("text_size") == 12, str(res.get("text_size")))
        run = r1.get("run") or {}
        rid = run.get("id")
        chk("run stamped", run.get("objects_stamped") == n_trace + 2, str(run))
        r2 = _send({"cmd": "run_python", "code": "result = runs()", "redraw": False, "tool": "vw_selftest"}, timeout=60)
        listed = (r2.get("result") or {}).get(rid, {})
        chk("run listed by vw_runs", listed.get("objects") == n_trace + 2, str(listed)[:120])
        r3 = _send({"cmd": "run_python", "code": "result = revert_run(%r)" % rid, "redraw": True,
                    "tool": "vw_selftest", "guard": True, "file": file}, timeout=60)
        chk("revert removed exactly the run", (r3.get("result") or {}).get("removed") == n_trace + 2,
            str(r3.get("result"))[:160])
        r4 = _send({"cmd": "run_python", "code": "result = 1", "redraw": False, "tool": "vw_selftest",
                    "guard": True, "file": "__selftest_no_such_file__.vwx"}, timeout=30)
        chk("wrong file refused", not r4.get("ok") and "REFUSED" in str(r4.get("error")))
        r5 = _send({"cmd": "run_python", "code": "vs.UndoOff()", "redraw": False, "tool": "vw_selftest",
                    "guard": True, "file": file}, timeout=30)
        chk("UndoOff refused", not r5.get("ok") and "UndoOff" in str(r5.get("error")))
        # preview layer (2.11): draw on preview, apply moves it to the real layer, then remove it
        rp = _send({"cmd": "run_python", "redraw": True, "tool": "vw_selftest", "guard": True, "file": file,
                    "code": ("vs.Layer(%r)\n"
                             "r = draw_trace(%r, preview=True)\n"
                             "a = preview_apply(%r)\n"
                             "result = {'draw': r, 'apply': a, 'on_target': vs.NumObj(vs.GetLayerByName(%r)),\n"
                             "          'preview_left': bool(vs.GetLayerByName(%r))}"
                             % (SELFTEST_LAYER, tpath, SELFTEST_LAYER, SELFTEST_LAYER,
                                "CLAUDE PREVIEW - " + SELFTEST_LAYER))}, timeout=120)
        pres = rp.get("result") or {}
        pdraw = pres.get("draw") or {}
        chk("preview draws on the preview layer", pdraw.get("preview_layers") == ["CLAUDE PREVIEW - " + SELFTEST_LAYER]
            and pdraw.get("objects_added_to_file") == n_trace, str(pdraw.get("preview_layers")) + " " + str(rp.get("error") or ""))
        chk("preview apply moves it and removes the preview layer",
            pres.get("on_target") == n_trace and pres.get("preview_left") is False, str(pres.get("apply")))
        prid = (rp.get("run") or {}).get("id")
        if prid:
            _send({"cmd": "run_python", "code": "result = revert_run(%r)" % prid, "redraw": True,
                   "tool": "vw_selftest", "guard": True, "file": file}, timeout=60)
        r6 = _send({"cmd": "run_python", "redraw": True, "tool": "vw_selftest", "guard": True, "file": file,
                    "code": ("L = vs.GetLayerByName(%r)\n"
                             "left = vs.NumObj(L) if L else 0\n"
                             "if L and left == 0:\n"
                             "    vs.DelObject(L)\n"
                             "result = {'left_on_layer': left, 'layer_removed': bool(L) and left == 0}"
                             % SELFTEST_LAYER)}, timeout=60)
        chk("test layer removed", (r6.get("result") or {}).get("layer_removed"), str(r6.get("result")))
        report["live"] = {"file": file, "all_pass": all(c["ok"] for c in checks), "checks": checks}
    return json.dumps(report, indent=1)


def _vw_window_id():
    try:
        import Quartz
    except Exception:
        return None
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    best, area = None, 0
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        owner = str(w.get("kCGWindowOwnerName", ""))
        if "Vectorworks" not in owner or w.get("kCGWindowLayer", 1) != 0:
            continue
        b = w.get("kCGWindowBounds", {})
        a = float(b.get("Width", 0)) * float(b.get("Height", 0))
        if a > area:
            best, area = int(w["kCGWindowNumber"]), a
    return best


@mcp.tool()
def vw_screenshot(max_px: int = 1600):
    """Picture of the Vectorworks window as it looks now (falls back to the main screen).

    Needs macOS Screen Recording permission for the Claude app (asked on first use).
    Use it to check drawings visually; it does not change anything.
    """
    path = os.path.join(tempfile.gettempdir(), "vw_mcp_shot_%d.png" % int(time.time()))
    wid = _vw_window_id()
    cmd = ["screencapture", "-x", "-o"] + (["-l%d" % wid] if wid else ["-m"]) + [path]
    try:
        subprocess.run(cmd, check=True, timeout=20, capture_output=True)
        subprocess.run(["sips", "-Z", str(max_px), path], check=False, timeout=20,
                       capture_output=True)
    except Exception as e:
        return "ERROR: screenshot failed (%s). Check System Settings > Privacy & Security > " \
               "Screen Recording and allow Claude, then restart Claude." % e
    if not os.path.exists(path) or os.path.getsize(path) < 1000:
        return "ERROR: screenshot is empty. Allow Claude under System Settings > Privacy & " \
               "Security > Screen Recording, then restart Claude."
    return Image(path=path)


@mcp.tool()
def vw_zoom(x0: float = 0, y0: float = 0, x1: float = 0, y1: float = 0, layer: str = "",
            fill: float = 0.5, screenshot: bool = True):
    """Pan and zoom the Vectorworks view, then return a screenshot.

    Give a box in document units (x0, y0, x1, y1) on the active layer's plane, or a
    layer name to fit everything on it. fill = share of the screen the area should
    take (0.5 leaves margin around it). Sized from a measured calibration of the view
    area (zoom_calibration.json); after a palette/monitor change re-measure with
    run_python("result = calibrate_zoom(<visible width in>, <visible height in>)")
    reading the rulers. The toolbar zoom % does not refresh after a scripted zoom - trust
    the rulers. Refuses once if the active file changed since Claude's last command.
    """
    if layer and not (x0 or y0 or x1 or y1):
        code = "result = zoom_layer(%r, %r)" % (layer, fill)
    else:
        code = "result = zoom_to(%r, %r, %r, %r, %r)" % (x0, y0, x1, y1, fill)
    resp = _send({"cmd": "run_python", "code": code, "redraw": True, "keep_context": True,
                  "tool": "vw_zoom"}, timeout=60)
    text = _fmt(resp)
    if not screenshot or not resp.get("ok"):
        return text
    time.sleep(1.5)  # let Vectorworks repaint before capturing (0.8 s gave stale pictures)
    shot = vw_screenshot()
    return [text, shot] if not isinstance(shot, str) else text + "\n\n" + shot


if __name__ == "__main__":
    mcp.run()
