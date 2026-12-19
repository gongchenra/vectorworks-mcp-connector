# Paste this into a Vectorworks script palette (Python) named "Start MCP Listener".
# It loads the real listener from disk, so future upgrades only replace that file.
# (Only needed for the old listener mode; direct mode needs nothing in Vectorworks.)
import os
exec(open(os.path.expanduser("~/Documents/VectorworksMCP/vw_listener.py"), encoding="utf-8").read())
