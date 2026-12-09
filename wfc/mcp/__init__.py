"""wfc-mcp: an MCP server that drives this project's wfc canvas over HTTP.

``wfc mcp`` is a stdio process. Each tool is one HTTP request to the Canvas
API; wfc-mcp never imports the engine or opens the database, so the canvas
stays the project's one writer. Modules here import only the standard
library, ``mcp``, ``httpx`` and ``wfc.layout`` (``tools/check_layering.py``
rule R5).
"""

from __future__ import annotations

from .server import build_server, serve

__all__ = ["build_server", "serve"]
