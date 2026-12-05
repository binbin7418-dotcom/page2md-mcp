#!/usr/bin/env python3
"""Test runner for Page2MD MCP.

Covers the converter and the MCP server end to end, using only local
fixtures (a localhost HTTP stub + file:// URLs - no external network):

  converter cases
    * tabbed docs fixture: ALL tab panels + <details> content must be
      present, chrome markers absent, completeness counts exact
    * messy article fixture: headings, nested lists, pipe table, code
      fence, blockquote, image alt, relative-link resolution
    * garbage inputs: empty URL, non-URL string, missing host
    * localhost 404 -> structured error mentioning HTTP 404
    * oversized page -> truncated flag set, output within the cap

  MCP protocol cases (spawn mcp_server.py, speak stdio JSON-RPC)
    * initialize -> serverInfo page2md, protocol 2024-11-05
    * tools/list -> exactly one tool: url_to_markdown
    * tools/call on the tabbed fixture (file://) -> all panels present
    * tools/call with an empty URL -> isError result, server stays up
    * tools/call again after the error -> server still answers

Prints PASS/FAIL per case and a final count; exit code 1 on failure.
"""

import json
import os
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT))

# Local mode only for the whole test run, whatever the caller exported.
os.environ.pop("PAGE2MD_RAPIDAPI_KEY", None)

import converter  # noqa: E402

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition), detail))
    print("%s %s%s" % ("PASS" if condition else "FAIL", name,
                       (" -- " + detail) if (detail and not condition) else ""))


class FixtureHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FIXTURES), **kwargs)

    def log_message(self, *args):  # keep test output clean
        pass


def start_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


# ---------------------------------------------------------------------------
# Converter cases
# ---------------------------------------------------------------------------

def converter_cases(port):
    base = "http://127.0.0.1:%d" % port

    # --- tabbed docs page: the completeness contract -----------------
    res = converter.url_to_markdown(base + "/tabbed.html")
    md = res["markdown"]
    comp = res["completeness"]
    check("tabbed: macOS panel included", "PANEL-ONE-MACOS-UNIQUE" in md)
    check("tabbed: hidden Windows panel included", "PANEL-TWO-WINDOWS-UNIQUE" in md)
    check("tabbed: display:none Linux panel included", "PANEL-THREE-LINUX-UNIQUE" in md)
    check("tabbed: <details> panel 1 included", "DETAILS-PANEL-UNIQUE" in md)
    check("tabbed: <details> panel 2 included", "DETAILS-SECOND-UNIQUE" in md)
    check("tabbed: panels_found == 5", comp["panels_found"] == 5,
          "got %r" % comp)
    check("tabbed: panels_included == panels_found",
          comp["panels_included"] == comp["panels_found"], "got %r" % comp)
    check("tabbed: not truncated", comp["truncated"] is False)
    check("tabbed: nav chrome stripped", "CHROME-NAV-MARKER" not in md)
    check("tabbed: footer chrome stripped", "CHROME-FOOTER-MARKER" not in md)
    check("tabbed: script stripped", "SCRIPT-MARKER-SHOULD-NOT-APPEAR" not in md)
    check("tabbed: title extracted", res["title"] == "Tabbed Docs Fixture - Install Guide",
          "got %r" % res["title"])
    check("tabbed: mode is local", res["mode"] == "local")

    # --- messy article ----------------------------------------------
    res = converter.url_to_markdown(base + "/article.html")
    md = res["markdown"]
    check("article: h1 rendered", "# The Messy Article & Its Discontents" in md)
    check("article: bold + inline code", "**bold claims**" in md and "`code()`" in md)
    check("article: relative link resolved",
          "[relative link](%s/relative/link)" % base in md)
    check("article: nested list child", "Nested child two" in md)
    check("article: deep ordered item", "Deep ordered beta" in md)
    check("article: ordered list numbering", "1. Do the first thing" in md)
    check("article: table header row", "| Plan | Pages | Price |" in md)
    check("article: table data row", "| Pro | 5,000 | $9 |" in md)
    check("article: pipe escaped in cell", "Pipe \\| in cell" in md)
    check("article: code fence kept", "```" in md and "CODE-BLOCK-UNIQUE" in md)
    check("article: blockquote kept", "> " in md and "QUOTE-UNIQUE" in md)
    check("article: image alt + resolved src",
          "![Pipeline diagram ALT-TEXT-UNIQUE](%s/img/diagram.png)" % base in md)
    check("article: trailing content kept", "TRAILING-UNIQUE" in md)
    check("article: chrome stripped",
          "CHROME-NAV-MARKER" not in md and "CHROME-FOOTER-MARKER" not in md)

    # --- garbage / edge inputs ---------------------------------------
    for label, bad in [("empty URL", ""), ("whitespace URL", "   "),
                       ("non-URL string", "just some words"),
                       ("missing host", "https://"),
                       ("unsupported scheme", "ftp://example.com/x")]:
        try:
            converter.url_to_markdown(bad)
            check("garbage: %s rejected" % label, False, "no error raised")
        except converter.ConvertError:
            check("garbage: %s rejected" % label, True)

    try:
        converter.url_to_markdown(base + "/missing-page.html")
        check("edge: localhost 404 errors", False, "no error raised")
    except converter.ConvertError as exc:
        check("edge: localhost 404 errors", "404" in str(exc), str(exc))

    # --- truncation honesty ------------------------------------------
    big_html = "<html><body>" + "".join(
        "<p>Paragraph %d with enough text to matter.</p>" % i
        for i in range(20000)
    ) + "</body></html>"
    md, _title, comp = converter.convert_html(big_html, "http://x.test/")
    check("truncate: flag set on oversized page", comp["truncated"] is True)
    check("truncate: output within cap",
          len(md) <= converter.MAX_MARKDOWN_CHARS,
          "len=%d" % len(md))
    check("truncate: note explains the cut",
          any("truncated" in n for n in comp["notes"]))


# ---------------------------------------------------------------------------
# MCP protocol cases
# ---------------------------------------------------------------------------

class McpClient:
    def __init__(self):
        env = dict(os.environ)
        env.pop("PAGE2MD_RAPIDAPI_KEY", None)
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "mcp_server.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, env=env,
        )
        self._id = 0

    def call(self, method, params=None):
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            req["params"] = params
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        return json.loads(line)

    def notify(self, method):
        self.proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=10)


def mcp_cases():
    client = McpClient()
    try:
        resp = client.call("initialize", {"protocolVersion": "2024-11-05"})
        result = resp.get("result", {})
        check("mcp: initialize protocol",
              result.get("protocolVersion") == "2024-11-05",
              "got %r" % result)
        check("mcp: initialize serverInfo",
              result.get("serverInfo", {}).get("name") == "page2md")
        client.notify("notifications/initialized")

        resp = client.call("tools/list")
        tools = resp.get("result", {}).get("tools", [])
        check("mcp: tools/list has url_to_markdown",
              [t.get("name") for t in tools] == ["url_to_markdown"],
              "got %r" % tools)

        tabbed_uri = (FIXTURES / "tabbed.html").as_uri()
        resp = client.call("tools/call", {
            "name": "url_to_markdown", "arguments": {"url": tabbed_uri}})
        result = resp.get("result", {})
        payload = json.loads(result["content"][0]["text"])
        md = payload.get("markdown", "")
        check("mcp: call converts tabbed fixture",
              "PANEL-TWO-WINDOWS-UNIQUE" in md
              and "PANEL-THREE-LINUX-UNIQUE" in md,
              "payload keys %r" % list(payload))
        check("mcp: call completeness complete",
              payload.get("completeness", {}).get("panels_found") == 5
              and payload.get("completeness", {}).get("panels_included") == 5,
              "got %r" % payload.get("completeness"))
        check("mcp: call not flagged error", result.get("isError") is False)

        resp = client.call("tools/call", {
            "name": "url_to_markdown", "arguments": {"url": ""}})
        result = resp.get("result", {})
        check("mcp: empty URL is a tool error", result.get("isError") is True)

        resp = client.call("tools/call", {
            "name": "nope", "arguments": {}})
        check("mcp: unknown tool is a tool error",
              resp.get("result", {}).get("isError") is True)

        resp = client.call("ping")
        check("mcp: server still alive after errors",
              resp.get("result") == {}, "got %r" % resp)
    finally:
        client.close()
    check("mcp: clean exit code", client.proc.returncode == 0,
          "rc=%r" % client.proc.returncode)


def main():
    server, port = start_server()
    try:
        converter_cases(port)
        mcp_cases()
    finally:
        server.shutdown()
    failed = [r for r in RESULTS if not r[1]]
    print("----")
    print("TOTAL: %d cases, %d passed, %d failed"
          % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    if failed:
        for name, _ok, detail in failed:
            print("FAILED: %s %s" % (name, detail))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
