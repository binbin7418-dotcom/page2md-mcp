# Page2MD MCP — 15-minute setup

One tool: `url_to_markdown` — paste a URL, get the page's real content
as clean Markdown, hidden tab panels included, plus a completeness
report (`panels_found`, `panels_included`, `truncated`, `notes`) so
missing content is never silent.

Pick **one** of the two routes. Route A needs no install at all.

## Route A — remote endpoint (fastest, ~2 minutes)

Hosted MCP endpoint, no API key, rate-limited:

```
https://page2md-api.pages.dev/mcp
```

Add it to any MCP client that supports remote (streamable HTTP) servers.
Generic shape:

```json
{
  "mcpServers": {
    "page2md": {
      "url": "https://page2md-api.pages.dev/mcp"
    }
  }
}
```

Claude Code:

```bash
claude mcp add --transport http page2md https://page2md-api.pages.dev/mcp
```

Then ask your agent: *"Convert https://docusaurus.io/docs to Markdown
with page2md and tell me how many panels it found."*

## Route B — local stdio server (~10 minutes)

Requirements: Python 3.8+ (standard library only, nothing to pip
install). Node is only needed for the `npx` form.

### B1. npx (once published to npm)

```json
{
  "mcpServers": {
    "page2md": {
      "command": "npx",
      "args": ["-y", "page2md-mcp"]
    }
  }
}
```

### B2. From source

```bash
git clone https://github.com/binbin7418-dotcom/page2md-mcp.git
cd page2md-mcp
python3 mcp_server.py   # speaks MCP over stdio; Ctrl-C to stop
```

Client config (Claude Desktop `claude_desktop_config.json`, Cursor
`.cursor/mcp.json`, etc.):

```json
{
  "mcpServers": {
    "page2md": {
      "command": "python3",
      "args": ["/absolute/path/to/page2md-mcp/mcp_server.py"]
    }
  }
}
```

### B3. Docker

```bash
docker build -t page2md .
docker run -i page2md
```

## Optional: hosted deep mode

Local mode converts with the bundled converter. To route conversions
through the hosted Page2MD API instead, set one env var in the client
config:

```json
"env": { "PAGE2MD_RAPIDAPI_KEY": "your_key_here" }
```

If the hosted call fails, the tool falls back to local conversion and
says so in the completeness notes — it never returns an empty shell.

## Verify it works (smoke test)

Local, from the repo root:

```bash
printf '%s\n%s\n%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"url_to_markdown","arguments":{"url":"https://example.com"}}}' \
  | python3 mcp_server.py
```

Expect three JSON-RPC responses: server info `page2md`, one tool
`url_to_markdown`, and a result whose `structuredContent.markdown`
contains the example page text with a `completeness` report.

Remote:

```bash
curl -s https://page2md-api.pages.dev/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

## Limits, stated plainly

- No JavaScript execution locally: content that only exists after
  client-side rendering is not in the served HTML and cannot be
  converted. The completeness report covers panels and truncation;
  it cannot detect content that was never in the HTML.
- Output is capped at 200,000 characters; truncation is flagged,
  never silent.
- Remote endpoint is rate-limited (10 requests/minute/IP) and meant
  for trial and light use; run locally or use deep mode for volume.

## Links

- Product page: https://newkwlab.com/page2md/
- Benchmark evidence (157/200 vs Defuddle 150/200, DOI
  10.57967/hf/12671): https://newkwlab.com/page2md/firecrawl-alternative/
