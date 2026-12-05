#!/usr/bin/env python3
"""Page2MD - core URL -> Markdown conversion (pure standard library).

Two modes:

  * Local mode (no key): fetch the page with urllib and convert the
    HTML to Markdown with a small html.parser-based DOM converter.
    No dependencies, nothing to pip install.

  * Deep mode: when the PAGE2MD_RAPIDAPI_KEY environment variable is
    set, POST the URL to the hosted Page2MD API on RapidAPI instead
    (endpoint contract: POST /convert {"url": ...} -> JSON with
    "markdown" / "title" / "url" fields - the same contract as the
    production backend). The gateway host defaults to the RapidAPI
    convention for the listing slug "page2md-url-to-clean-markdown-api"
    and can be overridden with PAGE2MD_RAPIDAPI_HOST /
    PAGE2MD_RAPIDAPI_PATH if a deployment differs.

Completeness rules (the reason this module exists):
  * Tabbed / collapsible sub-content (Docusaurus-style tab panels,
    role="tabpanel", <details>, hidden panels) is part of the page.
    The converter walks the whole DOM regardless of visibility, so
    every panel's content is included - never just the visible one.
  * Every result carries a "completeness" object:
    {panels_found, panels_included, truncated, notes}. If output had
    to be cut (size cap) or anything could not be included, that is
    stated there - a truncated result never pretends to be complete.
"""

import json
import os
import re
import urllib.error
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 Page2MD-MCP/1.0"
)
FETCH_TIMEOUT = 15          # seconds
MAX_FETCH_BYTES = 10 * 1024 * 1024
MAX_MARKDOWN_CHARS = 200_000

DEEP_KEY_ENV = "PAGE2MD_RAPIDAPI_KEY"
DEEP_HOST_ENV = "PAGE2MD_RAPIDAPI_HOST"
DEEP_PATH_ENV = "PAGE2MD_RAPIDAPI_PATH"
DEFAULT_DEEP_HOST = "page2md-url-to-clean-markdown-api.p.rapidapi.com"
DEFAULT_DEEP_PATH = "/convert"

# ---------------------------------------------------------------------------
# Tiny DOM
# ---------------------------------------------------------------------------

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}

# Page chrome / non-content: dropped with all their children.
DROP_TAGS = {
    "script", "style", "noscript", "iframe", "svg", "nav", "footer",
    "form", "button", "input", "select", "textarea", "object", "canvas",
    "video", "audio", "map",
}
DROP_ROLES = {"navigation", "banner", "contentinfo", "search"}


class Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag, attrs=None):
        self.tag = tag
        self.attrs = attrs or {}
        self.children = []  # mix of Node and str


class _DomBuilder(HTMLParser):
    """Lenient HTML -> DOM. Tolerates unclosed/mismatched tags."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("[document]")
        self._stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs))
        self._stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self._stack[-1].children.append(Node(tag, dict(attrs)))

    def handle_endtag(self, tag):
        # Pop back to the nearest matching open tag; ignore stray closers.
        for i in range(len(self._stack) - 1, 0, -1):
            if self._stack[i].tag == tag:
                del self._stack[i:]
                return

    def handle_data(self, data):
        if data:
            self._stack[-1].children.append(data)


def parse_html(html_text):
    builder = _DomBuilder()
    builder.feed(html_text)
    builder.close()
    return builder.root


# ---------------------------------------------------------------------------
# Panel detection (tabbed / collapsible sub-content)
# ---------------------------------------------------------------------------

_PANEL_CLASS_RE = re.compile(
    r"(tab[-_]?panel|tab[-_]?pane|tabs__panel|tabpanel|accordion[-_]?panel|"
    r"collapse[-_]?panel)",
    re.IGNORECASE,
)


def is_panel(node):
    if node.tag == "details":
        return True
    if (node.attrs.get("role") or "").lower() == "tabpanel":
        return True
    cls = node.attrs.get("class") or ""
    return bool(_PANEL_CLASS_RE.search(cls))


def find_panels(root):
    """All panel containers in the full tree (visibility ignored)."""
    found = []

    def walk(node):
        for child in node.children:
            if isinstance(child, Node):
                if is_panel(child):
                    found.append(child)
                walk(child)

    walk(root)
    return found


def is_dropped(node):
    if node.tag in DROP_TAGS:
        return True
    role = (node.attrs.get("role") or "").lower()
    return role in DROP_ROLES


# ---------------------------------------------------------------------------
# DOM -> Markdown rendering
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")

BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "dd", "details", "div",
    "dl", "dt", "fieldset", "figcaption", "figure", "h1", "h2", "h3",
    "h4", "h5", "h6", "hr", "li", "main", "ol", "p", "pre", "section",
    "summary", "table", "ul",
}


def _text_of(node):
    """All raw text under a node (for pre/code/title)."""
    parts = []
    for child in node.children:
        if isinstance(child, str):
            parts.append(child)
        elif not is_dropped(child):
            parts.append(_text_of(child))
    return "".join(parts)


class Renderer:
    def __init__(self, base_url):
        self.base = base_url
        self.panels_rendered = set()  # id() of panel nodes actually emitted

    # -- inline ------------------------------------------------------
    def inline(self, node):
        out = []
        for child in node.children:
            out.append(self._inline_child(child))
        return "".join(out)

    def _inline_child(self, child):
        if isinstance(child, str):
            return _WS_RE.sub(" ", child)
        if is_dropped(child):
            return ""
        tag = child.tag
        if tag in ("strong", "b"):
            inner = self.inline(child).strip()
            return "**%s**" % inner if inner else ""
        if tag in ("em", "i"):
            inner = self.inline(child).strip()
            return "*%s*" % inner if inner else ""
        if tag in ("s", "del", "strike"):
            inner = self.inline(child).strip()
            return "~~%s~~" % inner if inner else ""
        if tag == "code":
            return "`%s`" % _text_of(child).strip()
        if tag == "a":
            text = self.inline(child).strip()
            href = (child.attrs.get("href") or "").strip()
            if not href:
                return text
            if href.startswith("#"):
                return text or href
            return "[%s](%s)" % (text or href, urljoin(self.base, href))
        if tag == "img":
            src = (child.attrs.get("src") or "").strip()
            if not src:
                return ""
            alt = (child.attrs.get("alt") or "").strip()
            return "![%s](%s)" % (alt, urljoin(self.base, src))
        if tag == "br":
            return "\n"
        # Any other inline-ish tag: transparent.
        return self.inline(child)

    # -- blocks ------------------------------------------------------
    def blocks(self, node, depth=0):
        """Render a container's children as a list of block strings."""
        out = []
        inline_buf = []

        def flush_inline():
            text = "".join(inline_buf).strip()
            inline_buf.clear()
            if text:
                out.append(text)

        for child in node.children:
            if isinstance(child, str):
                if child.strip():
                    inline_buf.append(_WS_RE.sub(" ", child))
                continue
            if is_dropped(child):
                continue
            if is_panel(child):
                self.panels_rendered.add(id(child))
            tag = child.tag
            if tag in BLOCK_TAGS or tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                flush_inline()
                rendered = self.block(child, depth)
                if rendered:
                    out.extend(rendered)
            else:
                inline_buf.append(self._inline_child(child))
        flush_inline()
        return out

    def block(self, node, depth=0):
        tag = node.tag
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(tag[1])
            text = self.inline(node).strip()
            return ["#" * level + " " + text] if text else []
        if tag == "p":
            text = self.inline(node).strip()
            return [text] if text else []
        if tag == "hr":
            return ["---"]
        if tag == "pre":
            raw = _text_of(node).strip("\n")
            return ["```\n%s\n```" % raw] if raw.strip() else []
        if tag == "blockquote":
            inner = "\n\n".join(self.blocks(node, depth))
            if not inner.strip():
                return []
            quoted = "\n".join(
                ("> " + line) if line.strip() else ">" for line in inner.split("\n")
            )
            return [quoted]
        if tag in ("ul", "ol"):
            lines = self._list_lines(node, depth)
            return ["\n".join(lines)] if lines else []
        if tag == "table":
            rendered = self._table(node)
            return [rendered] if rendered else []
        if tag == "details":
            parts = []
            for child in node.children:
                if isinstance(child, Node) and child.tag == "summary":
                    text = self.inline(child).strip()
                    if text:
                        parts.append("**%s**" % text)
                elif isinstance(child, Node):
                    if is_panel(child):
                        self.panels_rendered.add(id(child))
                    # Render each non-summary child as its own block(s).
                    wrapper = Node("div")
                    wrapper.children = [child]
                    parts.extend(self.blocks(wrapper, depth))
                elif isinstance(child, str) and child.strip():
                    parts.append(_WS_RE.sub(" ", child).strip())
            return parts
        if tag == "summary":
            text = self.inline(node).strip()
            return ["**%s**" % text] if text else []
        if tag in ("dl",):
            lines = []
            for child in node.children:
                if isinstance(child, Node) and child.tag == "dt":
                    text = self.inline(child).strip()
                    if text:
                        lines.append("**%s**" % text)
                elif isinstance(child, Node) and child.tag == "dd":
                    text = self.inline(child).strip()
                    if text:
                        lines.append(": " + text)
            return ["\n".join(lines)] if lines else []
        # Generic block container (div/section/article/li/...).
        return self.blocks(node, depth)

    def _list_lines(self, node, depth):
        ordered = node.tag == "ol"
        lines = []
        index = 0
        for child in node.children:
            if not (isinstance(child, Node) and child.tag == "li"):
                continue
            index += 1
            marker = "%d." % index if ordered else "-"
            indent = "  " * depth
            # Split the li into its own inline content and nested lists.
            own = Node("div")
            nested = []
            for grand in child.children:
                if isinstance(grand, Node) and grand.tag in ("ul", "ol"):
                    nested.append(grand)
                else:
                    own.children.append(grand)
            text = self.inline(own).strip()
            lines.append(("%s%s %s" % (indent, marker, text)).rstrip())
            for sub in nested:
                lines.extend(self._list_lines(sub, depth + 1))
            # Non-list block children (e.g. <p> inside <li>) follow as text.
            for grand in child.children:
                if isinstance(grand, Node) and grand.tag in ("p", "div") \
                        and grand.children:
                    extra = self.inline(grand).strip()
                    if extra and extra != text:
                        lines.append("%s  %s" % (indent, extra))
        return lines

    def _table(self, node):
        rows = []

        def collect_rows(parent):
            for child in parent.children:
                if isinstance(child, Node):
                    if child.tag == "tr":
                        rows.append(child)
                    elif child.tag in ("thead", "tbody", "tfoot"):
                        collect_rows(child)

        collect_rows(node)
        if not rows:
            return ""

        def cells(tr):
            out = []
            for child in tr.children:
                if isinstance(child, Node) and child.tag in ("td", "th"):
                    text = self.inline(child).strip()
                    out.append(text.replace("|", "\\|").replace("\n", " "))
            return out

        grid = [cells(tr) for tr in rows]
        width = max(len(r) for r in grid)
        if width == 0:
            return ""
        grid = [r + [""] * (width - len(r)) for r in grid]
        lines = ["| " + " | ".join(grid[0]) + " |",
                 "| " + " | ".join(["---"] * width) + " |"]
        for row in grid[1:]:
            lines.append("| " + " | ".join(row) + " |")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTML -> Markdown
# ---------------------------------------------------------------------------

def _find_first(node, tag):
    for child in node.children:
        if isinstance(child, Node):
            if child.tag == tag:
                return child
            hit = _find_first(child, tag)
            if hit is not None:
                return hit
    return None


def convert_html(html_text, base_url):
    """Convert an HTML document to (markdown, title, completeness dict)."""
    root = parse_html(html_text)
    panels = find_panels(root)
    notes = []

    title_node = _find_first(root, "title")
    title = _WS_RE.sub(" ", _text_of(title_node)).strip() if title_node else ""

    body = _find_first(root, "body") or root
    renderer = Renderer(base_url)
    blocks = renderer.blocks(body)
    markdown = "\n\n".join(b for b in blocks if b.strip())
    markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip()

    panels_included = sum(1 for p in panels if id(p) in renderer.panels_rendered)
    if panels:
        notes.append(
            "page contains %d tabbed/collapsible panel(s); %d included in full"
            % (len(panels), panels_included)
        )
        if panels_included < len(panels):
            notes.append(
                "%d panel(s) sat inside stripped page chrome and were not included"
                % (len(panels) - panels_included)
            )

    truncated = False
    if len(markdown) > MAX_MARKDOWN_CHARS:
        cut = markdown.rfind("\n", 0, MAX_MARKDOWN_CHARS)
        if cut < MAX_MARKDOWN_CHARS // 2:
            cut = MAX_MARKDOWN_CHARS
        markdown = markdown[:cut].rstrip()
        truncated = True
        notes.append(
            "output truncated at %d of the converted characters (size cap)"
            % MAX_MARKDOWN_CHARS
        )

    completeness = {
        "panels_found": len(panels),
        "panels_included": panels_included,
        "truncated": truncated,
        "notes": notes,
    }
    return markdown, title, completeness


# ---------------------------------------------------------------------------
# Fetching (local mode)
# ---------------------------------------------------------------------------

class ConvertError(Exception):
    pass


def _decode(body, content_type):
    charset = None
    if content_type:
        match = re.search(r"charset=([\w.-]+)", content_type, re.IGNORECASE)
        if match:
            charset = match.group(1)
    if not charset:
        match = re.search(
            rb"<meta[^>]+charset=[\"']?([\w.-]+)", body[:4096], re.IGNORECASE
        )
        if match:
            charset = match.group(1).decode("ascii", "replace")
    for enc in (charset, "utf-8"):
        if not enc:
            continue
        try:
            return body.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return body.decode("utf-8", "replace")


def fetch_url(url):
    """Return (html_text, final_url, content_type). Raises ConvertError."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as resp:
            body = resp.read(MAX_FETCH_BYTES + 1)
            final_url = resp.geturl()
            content_type = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        raise ConvertError("HTTP %d fetching %s" % (exc.code, url)) from exc
    except urllib.error.URLError as exc:
        raise ConvertError("fetch failed for %s: %s" % (url, exc.reason)) from exc
    except (ValueError, OSError) as exc:
        raise ConvertError("fetch failed for %s: %s" % (url, exc)) from exc
    if len(body) > MAX_FETCH_BYTES:
        body = body[:MAX_FETCH_BYTES]
    return _decode(body, content_type), final_url, content_type


def convert_local(url):
    html_text, final_url, content_type = fetch_url(url)
    if content_type and "text/plain" in content_type:
        text = html_text.strip()
        truncated = len(text) > MAX_MARKDOWN_CHARS
        if truncated:
            text = text[:MAX_MARKDOWN_CHARS]
        return {
            "url": url,
            "final_url": final_url,
            "title": "",
            "markdown": text,
            "chars": len(text),
            "mode": "local",
            "completeness": {
                "panels_found": 0,
                "panels_included": 0,
                "truncated": truncated,
                "notes": ["plain-text response, returned as-is"],
            },
        }
    markdown, title, completeness = convert_html(html_text, final_url)
    return {
        "url": url,
        "final_url": final_url,
        "title": title,
        "markdown": markdown,
        "chars": len(markdown),
        "mode": "local",
        "completeness": completeness,
    }


# ---------------------------------------------------------------------------
# Deep mode (hosted Page2MD API on RapidAPI)
# ---------------------------------------------------------------------------

def convert_deep(url, api_key):
    host = os.environ.get(DEEP_HOST_ENV) or DEFAULT_DEEP_HOST
    path = os.environ.get(DEEP_PATH_ENV) or DEFAULT_DEEP_PATH
    endpoint = "https://%s%s" % (host, path)
    payload = json.dumps({"url": url}).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-RapidAPI-Key": api_key,
            "X-RapidAPI-Host": host,
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise ConvertError("deep API HTTP %d" % exc.code) from exc
    except (urllib.error.URLError, ValueError, OSError) as exc:
        raise ConvertError("deep API request failed: %s" % exc) from exc
    if not isinstance(data, dict) or data.get("error"):
        detail = data.get("message") if isinstance(data, dict) else None
        raise ConvertError("deep API error: %s" % (detail or "unexpected response"))
    markdown = data.get("markdown") or ""
    truncated = len(markdown) > MAX_MARKDOWN_CHARS
    if truncated:
        markdown = markdown[:MAX_MARKDOWN_CHARS]
    return {
        "url": url,
        "final_url": data.get("url") or url,
        "title": data.get("title") or "",
        "markdown": markdown,
        "chars": len(markdown),
        "mode": "deep",
        "completeness": {
            "panels_found": 0,
            "panels_included": 0,
            "truncated": truncated,
            "notes": [
                "converted by the hosted Page2MD API; panel-level "
                "completeness is determined by the hosted converter and "
                "is not separately reported by it"
            ],
        },
    }


# ---------------------------------------------------------------------------
# Entry point used by the MCP server (and the tests)
# ---------------------------------------------------------------------------

_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def url_to_markdown(raw_url):
    """Convert one URL. Returns a result dict; raises ConvertError."""
    if raw_url is None or not str(raw_url).strip():
        raise ConvertError("missing or empty url")
    url = str(raw_url).strip()
    if not _URL_SCHEME_RE.match(url):
        raise ConvertError("not a URL (missing scheme): %r" % url)
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https", "file"):
        raise ConvertError("unsupported URL scheme: %s" % parsed.scheme)
    if parsed.scheme in ("http", "https") and not parsed.netloc:
        raise ConvertError("not a URL (missing host): %r" % url)

    api_key = os.environ.get(DEEP_KEY_ENV)
    if api_key:
        try:
            return convert_deep(url, api_key)
        except ConvertError as exc:
            result = convert_local(url)
            result["completeness"]["notes"].insert(
                0, "deep mode failed (%s); fell back to local conversion" % exc
            )
            return result
    return convert_local(url)
