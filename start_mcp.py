# Loaded by the "Start MCP Listener" menu command in Vectorworks.
import os, traceback, vs
try:
    exec(open(os.path.expanduser("~/Documents/VectorworksMCP/vw_listener.py"), encoding="utf-8").read())
except Exception:
    vs.AlrtDialog(traceback.format_exc())
