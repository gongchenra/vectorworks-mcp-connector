# Third-party software

vectorworks-mcp-connector's own code is under the MIT licence (see `LICENSE`). It does not
include any third-party code. When the MCP server starts, `uv` downloads these Python packages
from PyPI onto your Mac. Each keeps its own licence:

| Package | Used for | Licence |
|---|---|---|
| mcp | the MCP server | MIT |
| pyobjc-framework-Quartz | finding the Vectorworks window for screenshots | MIT |
| PyMuPDF | reading vector PDFs (`vw_import_pdf`) and PDF pages (`vw_import_image`) | **GNU AGPL-3.0**, or a commercial licence from Artifex |
| Pillow | images | MIT-CMU |
| Shapely | joining wall lines into wall shapes | BSD-3-Clause |
| opencv-python-headless | finding walls in pictures (`vw_import_image`) | Apache-2.0 |

## About PyMuPDF and the AGPL

PyMuPDF is dual-licensed: GNU AGPL-3.0 or a commercial licence from Artifex. The AGPL has
conditions about sharing source code when software built on it is distributed or offered to
others over a network. If you only run this connector on your own Mac, most people consider
that ordinary use. If you plan to change it and pass it on, bundle it into a product, or run it
as a service for others, read the AGPL and PyMuPDF's licensing page
(https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright), or ask Artifex
about a commercial licence. This note is not legal advice.

Vectorworks is a trademark of Vectorworks, Inc. This project is not affiliated with or endorsed
by Vectorworks, Inc. The Vectorworks function reference pages that `vw_api_help` shows are
downloaded from Vectorworks' public developer-scripting repository on GitHub when you ask
for them, and are not included here.
