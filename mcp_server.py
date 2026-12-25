#!/usr/bin/env python3
"""Page2MD - MCP server wrapper.

Exposes the URL -> Markdown converter in converter.py through the
Model Context Protocol over stdio, so the tool can be registered as
an MCP server (e.g. on Glama).

Implementation notes:
  * Pure Python standard library - no pip dependencies, mirroring
    converter.py's zero-dependency design.
  * All conversion logic lives in converter.py; nothing is
    reimplemented here, so results are identical to calling the
    converter directly.
  * Transport: newline-delimited JSON-RPC 2.0 on stdin/stdout, the
    standard MCP stdio framing. Handled methods: initialize, ping,
    tools/list, tools/call. Notifications are accepted silently.

Tools:
  url_to_markdown  {url: string}  -> Markdown + completeness report

Like the converter, deep mode activates automatically when the
PAGE2MD_RAPIDAPI_KEY environment variable is set.
"""

import json
import sys

import converter

SERVER_NAME = "page2md"
SERVER_VERSION = "1.1.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "url_to_markdown",
        "title": "Convert URL / docs page to Markdown",
        "description": (
            "Fetch a web page and convert its real content to clean "
            "Markdown: headings, paragraphs, links, images, lists, "
            "blockquotes, code blocks and tables, with nav/footer "
            "chrome stripped. Tabbed and collapsible panels (e.g. "
            "documentation tabs, <details>) are included in full - "
            "not just the visible panel - and the result carries a "
            "completeness report {panels_found, panels_included, "
            "truncated, notes} so missing or cut content is never "
            "silent. Without an API key the conversion runs locally; "
            "with PAGE2MD_RAPIDAPI_KEY set it uses the hosted "
            "Page2MD API on RapidAPI."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "The page URL to convert (http/https).",
                },
            },
            "required": ["url"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
]


# ---------------------------------------------------------------------------
# Tool implementation (thin adapter over converter.py)
# ---------------------------------------------------------------------------

def _tool_result(payload, is_error=False):
    return {
        "content": [
            {"type": "text", "text": json.dumps(payload, ensure_ascii=False)}
        ],
        "structuredContent": payload,
        "isError": is_error,
    }


def call_tool(name, arguments):
    if not isinstance(arguments, dict):
        arguments = {}
    if name == "url_to_markdown":
        if "url" not in arguments:
            return _tool_result(
                {"error": "missing required argument: url"}, is_error=True
            )
        try:
            result = converter.url_to_markdown(arguments["url"])
        except converter.ConvertError as exc:
            return _tool_result(
                {"url": arguments["url"], "error": str(exc)}, is_error=True
            )
        return _tool_result(result)
    return _tool_result({"error": "unknown tool: %s" % name}, is_error=True)


# ---------------------------------------------------------------------------
# JSON-RPC plumbing
# ---------------------------------------------------------------------------

def handle(request):
    """Return the response object for one request, or None for notifications."""
    if not isinstance(request, dict):
        return None
    method = request.get("method")
    req_id = request.get("id")
    is_notification = req_id is None

    if method == "initialize":
        params = request.get("params") or {}
        result = {
            "protocolVersion": params.get("protocolVersion")
            or DEFAULT_PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = request.get("params") or {}
        result = call_tool(params.get("name"), params.get("arguments"))
    elif is_notification:
        return None  # notifications/initialized and friends: no reply
    else:
        if is_notification:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": "method not found: %s" % method},
        }
    if is_notification:
        return None
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main():
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue  # undecodable line: skip, never crash the server
        try:
            response = handle(request)
        except Exception as exc:  # noqa: BLE001 - report, never crash
            req_id = request.get("id") if isinstance(request, dict) else None
            if req_id is None:
                continue
            response = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32603,
                    "message": "internal error: %s" % type(exc).__name__,
                },
            }
        if response is not None:
            out.write(json.dumps(response, ensure_ascii=False) + "\n")
            out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
