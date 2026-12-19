# vectorworks-mcp-connector

An MCP connector that lets Claude work inside **Vectorworks 2026 on macOS**: read the open
drawing, run Vectorworks Python, import plans from PDFs and pictures, and check drawing sets -
with safety rails built for real project files.

Version 2.13.0. Community project, not affiliated with or endorsed by Vectorworks, Inc.
Vectorworks is a trademark of Vectorworks, Inc. MIT licence; the PDF import relies on
PyMuPDF, which is AGPL-licensed - see `THIRD_PARTY_NOTICES.md`.

## What it does

- **Reads the file**: `vw_inspect` (layers, classes, selection, object counts, class-style check),
  `vw_inspect_object` (every record field of a selected door, window, title block or wall).
- **Runs Vectorworks Python**: `run_python`, with helpers preloaded and `vw_api_help` to check
  function names against the running Vectorworks and the official function reference.
- **Imports plans**: `vw_import_pdf` turns a CAD-exported vector PDF into classed linework (walls
  as closed shapes, doors and swings, glazing, millwork, overhead lines), optionally real walls;
  `vw_import_image` drafts walls from a picture or scan. Class names come from a profile
  (`tools/profiles/ncs.json`, US National CAD Standard style, or your own).
- **Checks drawing sets**: `vw_qa`, a read-only review of the sheet set (title blocks, sheet and
  page numbers, sheet index, references to missing sheets, code editions, drawing labels).
- **Sees your edits**: `vw_diff` reports what you changed by hand since Claude last looked.
- **Looks at the drawing**: `vw_zoom` and `vw_screenshot`.

## Safety first

`run_python` can run any code inside Vectorworks. Work on a copy of a file until you trust the
setup, and check Claude's work before you save. The connector helps:
- **Preview, then apply**: drawing tools draw on a "CLAUDE PREVIEW - <layer>" layer first;
  `vw_preview` applies or discards it after you approve.
- **Run IDs**: every object Claude adds is stamped; `vw_runs(revert=...)` removes exactly one run.
  (Vectorworks can merge back-to-back commands into one Cmd+Z, so use this instead of undo.)
- **File guard**: drawing commands name the file they are for and refuse if another file is open.
- **Refusals**: calls known to crash Vectorworks (and `UndoOff`) are refused before they run.
- **Never saves**: the connector does not save your file; that stays your decision.
- **Self-test**: `vw_selftest` checks drawing, run IDs, revert and refusals in a scratch file.
  Run it after every update.
- **Untrusted files**: a PDF, picture or drawing from someone else can contain text written to
  steer an AI. Read what Claude proposes before you approve `run_python` or apply a preview,
  especially when working from outside files.
- **Your data**: what Claude reads from a drawing (names, addresses, layouts) is sent to the AI
  service you use. Check your client agreements before using it on confidential projects.
  Every command is logged locally in `logs/`.

## Official Vectorworks MCP server

Vectorworks has an official MCP server in public beta (Vectorworks 2027). This connector runs on
Vectorworks 2026 and focuses on architects' production work: plan import, sheet QA, edit
tracking and the safety rails above. The two can be compared side by side on 2027.

## Requirements

- macOS and Vectorworks 2026 (developed and tested on 2026)
- Claude desktop app (or another MCP client that runs local servers)
- [uv](https://docs.astral.sh/uv/), which installs the Python packages on first start

## Files

The instructions assume the folder is `~/Documents/VectorworksMCP`.
- `vw_mcp_server.py`: the MCP server Claude launches.
- `vw_listener.py`: runs inside Vectorworks and executes each command.
- `tools/`: PDF import (pdf_vectors, refine, walls, wall_lines), image import (image_plan),
  sheet QA (qa_sheets), regression test (selftest), class profiles.
- `start_listener_palette_script.py`, `start_mcp.py`: only for the old listener mode.
- `check_publish.py`: scans a folder for words you never want to publish.
- `CHANGELOG.md`: what changed in each version.
- `THIRD_PARTY_NOTICES.md`: the Python packages it downloads and their licences.

## 1. Install uv (one time)
In Terminal:

    curl -LsSf https://astral.sh/uv/install.sh | sh

## 2. Add the server to Claude
Claude app → Settings → Developer → Edit Config, then add inside `"mcpServers"`
(replace `YOURNAME` with the Mac user name - run `whoami` in Terminal; the config file does not understand `~`):

    "vectorworks": {
      "command": "/Users/YOURNAME/.local/bin/uv",
      "args": ["run", "--script", "/Users/YOURNAME/Documents/VectorworksMCP/vw_mcp_server.py"]
    }

Save the file and fully quit and reopen Claude (Cmd+Q). The first start downloads its packages and can take a minute.

## 3. Add the listener to Vectorworks (one time)
1. Open the Resource Manager → New Resource → Script. Make a new script palette named `Claude MCP`.
2. Name the script `Start MCP Listener`, set Language to **Python**, and paste the line from `start_listener_palette_script.py` (it uses `~`, so it works for any user).

## 4. Allow screenshots (one time, optional)
The first time Claude uses `vw_screenshot`, macOS asks for Screen Recording permission for Claude.
Allow it under System Settings → Privacy & Security → Screen Recording, then restart Claude.
Screenshots work even when the listener is stopped.

## Using it (direct mode, nothing to start)
Just open Vectorworks 2026 with your drawing and ask Claude. Each command is sent with the
AppleScript command "run VectorScript", which starts Python with PythonExecute (the same
way a palette script does). Vectorworks is only busy for the moment a command runs
(a few ms) and stays usable in between.

Do NOT switch to AppleScript "run Python script" (VW_MCP_DIRECT_VIA=python): it reads fine
but CRASHED Vectorworks on the first geometry call (vs.Rect + DelObject, 2026-11-16).

The first time, macOS asks "Claude wants to control Vectorworks 2026" - click OK. If you
clicked Don't Allow: System Settings > Privacy & Security > Automation > Claude > Vectorworks.

`state` now lasts until you quit Vectorworks. Updating `vw_listener.py` takes effect on the
next command (no restart needed); updating `vw_mcp_server.py` still needs Claude restarted.

## Old way: the listener loop (still works)
If the listener is running, Claude uses it automatically. Set `VW_MCP_MODE=listener` (or
`direct`) in the server's env to force one way.

1. In Vectorworks, double-click **Start MCP Listener**. A "Claude MCP listener" box shows the last command and the minutes until auto-stop. Vectorworks is busy while it listens - that's expected.
2. Ask Claude to work in Vectorworks.
3. To get control back: click **Cancel** in the listener box, wait 30 idle minutes, or run `touch ~/.vw_mcp_stop` in Terminal.

Back-to-back Claude commands can merge into ONE undo step (tested 2026-12-03); take back a single command with `vw_runs(revert=...)`. Your active layer and class are put back after every Claude command.
Port is 7400. To change it, set `VW_MCP_PORT` in both places.

## Private files (never publish)
- `private/` - your config and office class profiles
- `snapshots/` - vw_diff fingerprints of your drawings
- `logs/` - every command, with file names and code
- `zoom_calibration.json` - your screen's calibration
- `_backup*/` - old versions

## Safety
- Code using API calls known to crash Vectorworks (currently `GetVPLayerVisibility`) is refused before it runs. Add names to `BLOCKED` in `vw_listener.py`.
- Every command is logged to `~/Documents/VectorworksMCP/logs/vw_mcp_log.jsonl` (time, command, code, ok/error, seconds).
- If the connection drops mid-command, Claude is told the listener stopped or Vectorworks may have crashed, and not to resend blindly.

## Before publishing your own copy
`check_publish.py` scans a folder for words you never want to publish (office name, project
numbers, client names, your own folder paths) and refuses if it finds any:

    python3 check_publish.py <folder to publish> <your blocklist.txt>

Keep the blocklist outside the published folder (e.g. in `private/`), since it lists exactly
those words. One regular expression per line; lines starting with `#` are comments.

## Upgrading
Replace the files, then quit and reopen Claude (Cmd+Q). `vw_listener.py` changes take effect on the next command; `vw_ping` warns if the server and listener versions differ.

## Support and licence

This is a personal project shared as is. Bug reports are welcome; fixes and answers come as time
allows. MIT licence (see `LICENSE`); the packages it installs keep their own licences
(see `THIRD_PARTY_NOTICES.md`).
