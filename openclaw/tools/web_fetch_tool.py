"""Web fetch tool — Fetch and parse web page content.

Reference: web-fetch.ts in reference repo tools.

Provides the agent with the ability to retrieve content from URLs
and convert it to readable text/markdown.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from .base import (
    ToolDefinition,
    ToolResult,
    text_result,
    error_result,
    read_string_param,
    read_number_param,
    read_bool_param,
)

log = logging.getLogger(__name__)


# =============================================================================
# SCHEMA
# =============================================================================

WEB_FETCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {
            "type": "string",
            "description": "The URL to fetch content from",
        },
        "selector": {
            "type": "string",
            "description": "Optional CSS selector to extract specific content from the page",
        },
        "max_length": {
            "type": "integer",
            "description": "Maximum character length of returned content (default: 20000)",
        },
        "raw": {
            "type": "boolean",
            "description": "If true, return raw HTML instead of extracted text (default: false)",
        },
    },
    "required": ["url"],
}

WEB_FETCH_DESCRIPTION = (
    "Fetch content from a URL and return it as readable text. "
    "Useful for reading web pages, documentation, APIs, or any online resource. "
    "By default, HTML is converted to clean text; use raw=true for HTML."
)


# =============================================================================
# SSRF PROTECTION
# =============================================================================

_BLOCKED_HOSTS = {
    "localhost", "127.0.0.1", "0.0.0.0", "::1",
    "169.254.169.254",  # AWS metadata
    "metadata.google.internal",  # GCP metadata
}


def _is_safe_url(url: str) -> bool:
    """Basic SSRF protection — block local/metadata URLs."""
    from urllib.parse import urlparse
    try:
        parsed = urlparse(url)
    except Exception:
        return False

    if not parsed.scheme or parsed.scheme not in ("http", "https"):
        return False

    hostname = (parsed.hostname or "").lower()
    if hostname in _BLOCKED_HOSTS:
        return False

    # Block private IP ranges
    import ipaddress
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            return False
    except ValueError:
        pass  # Not an IP address, that's fine

    return True


# =============================================================================
# HTML → TEXT CONVERSION
# =============================================================================

def _html_to_text(html: str, selector: str | None = None) -> str:
    """Convert HTML to readable text.

    Uses a simple regex-based approach. For better results, install
    beautifulsoup4 and html2text.
    """
    try:
        # Try using beautifulsoup4 + html2text if available
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")

        if selector:
            elements = soup.select(selector)
            if elements:
                html = "\n".join(str(el) for el in elements)
                soup = BeautifulSoup(html, "html.parser")

        # Remove script and style elements
        for tag in soup(["script", "style", "nav", "footer", "header"]):
            tag.decompose()

        try:
            import html2text
            h = html2text.HTML2Text()
            h.ignore_links = False
            h.ignore_images = True
            h.body_width = 0
            return h.handle(str(soup)).strip()
        except ImportError:
            return soup.get_text(separator="\n", strip=True)

    except ImportError:
        # Fallback: regex-based HTML stripping
        text = html
        if selector:
            # Basic selector extraction (id or class)
            pattern = rf'<[^>]*(?:id|class)=["\'][^"\']*{re.escape(selector.lstrip("#."))}[^"\']*["\'][^>]*>.*?</[^>]+>'
            matches = re.findall(pattern, text, re.DOTALL | re.IGNORECASE)
            if matches:
                text = "\n".join(matches)

        # Remove script/style blocks
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", text, flags=re.DOTALL | re.IGNORECASE)
        # Remove HTML tags
        text = re.sub(r"<[^>]+>", " ", text)
        # Decode entities
        import html
        text = html.unescape(text)
        # Clean whitespace
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(r" *\n *", "\n", text)
        return text


# =============================================================================
# EXECUTE
# =============================================================================

async def web_fetch_execute(
    tool_call_id: str,
    args: dict[str, Any],
) -> ToolResult:
    """Execute the 'web_fetch' tool."""
    try:
        url = read_string_param(args, "url", required=True, label="url")
    except ValueError as exc:
        return error_result(str(exc))
    if not url:
        return error_result("url is required")

    # Validate URL
    if not _is_safe_url(url):
        return error_result(
            f"URL not allowed: {url}. Only public HTTP/HTTPS URLs are permitted."
        )

    selector = read_string_param(args, "selector")
    max_length = read_number_param(args, "max_length", integer=True) or 20000
    max_length = max(100, min(max_length, 100000))
    raw = read_bool_param(args, "raw", default=False)

    import httpx
    try:
        async with httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=5),
        ) as client:
            resp = await client.get(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; OpenClaw/1.0; +https://openclaw.dev)",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
            )
            resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        return error_result(f"HTTP {exc.response.status_code}: {url}")
    except httpx.TimeoutException:
        return error_result(f"Request timed out: {url}")
    except Exception as exc:
        log.error("web_fetch_error", extra={"url": url, "error": str(exc)})
        return error_result(f"Failed to fetch: {exc}")

    content_type = resp.headers.get("content-type", "")
    body = resp.text

    # If JSON, return as-is
    if "application/json" in content_type:
        import json
        try:
            data = json.loads(body)
            formatted = json.dumps(data, indent=2)
            if len(formatted) > max_length:
                formatted = formatted[:max_length] + "\n...(truncated)"
            return text_result(formatted, url=url, contentType=content_type, statusCode=resp.status_code)
        except json.JSONDecodeError:
            pass

    # If plain text, return directly
    if "text/plain" in content_type:
        if len(body) > max_length:
            body = body[:max_length] + "\n...(truncated)"
        return text_result(body, url=url, contentType=content_type, statusCode=resp.status_code)

    # HTML → convert to text
    if raw:
        content = body
    else:
        content = _html_to_text(body, selector=selector)

    if len(content) > max_length:
        content = content[:max_length] + "\n...(truncated)"

    return text_result(
        content,
        url=url,
        contentType=content_type,
        statusCode=resp.status_code,
        charCount=len(content),
    )


# =============================================================================
# TOOL FACTORY
# =============================================================================

def create_web_fetch_tool() -> ToolDefinition:
    """Create the 'web_fetch' tool definition."""
    return ToolDefinition(
        name="web_fetch",
        label="web_fetch",
        description=WEB_FETCH_DESCRIPTION,
        parameters=WEB_FETCH_SCHEMA,
        execute=web_fetch_execute,
    )
