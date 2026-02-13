"""Web search tool — Search the web for real-time information.

Reference: web-search.ts in reference repo tools.

Provides the agent with the ability to search the web using
configurable search providers (Google, Bing, DuckDuckGo, SearXNG).
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Awaitable

from .base import (
    ToolDefinition,
    ToolResult,
    text_result,
    json_result,
    error_result,
    read_string_param,
    read_number_param,
)

log = logging.getLogger(__name__)


# =============================================================================
# SCHEMA
# =============================================================================

WEB_SEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "The search query to execute",
        },
        "num_results": {
            "type": "integer",
            "description": "Maximum number of results to return (default: 5, max: 10)",
        },
        "provider": {
            "type": "string",
            "description": "Search provider to use: 'google', 'bing', 'duckduckgo', 'searxng'. Defaults to configured provider.",
            "enum": ["google", "bing", "duckduckgo", "searxng"],
        },
    },
    "required": ["query"],
}

WEB_SEARCH_DESCRIPTION = (
    "Search the web for real-time information. Returns titles, URLs, and snippets "
    "from search results. Use this when you need current information, documentation, "
    "or facts that may not be in your training data."
)


# =============================================================================
# SEARCH PROVIDER TYPES
# =============================================================================

SearchResult = dict[str, Any]  # {title, url, snippet, position}

WebSearchFn = Callable[
    [str, int, str | None],  # (query, num_results, provider)
    Awaitable[list[SearchResult]]
]


async def _google_search(query: str, num_results: int, api_key: str | None = None, cx: str | None = None) -> list[SearchResult]:
    """Search using Google Custom Search API."""
    import httpx

    if not api_key or not cx:
        raise ValueError("Google search requires GOOGLE_API_KEY and GOOGLE_CX environment variables")

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            "https://www.googleapis.com/customsearch/v1",
            params={"key": api_key, "cx": cx, "q": query, "num": min(num_results, 10)},
        )
        resp.raise_for_status()
        data = resp.json()

    results: list[SearchResult] = []
    for i, item in enumerate(data.get("items", []), 1):
        results.append({
            "title": item.get("title", ""),
            "url": item.get("link", ""),
            "snippet": item.get("snippet", ""),
            "position": i,
        })
    return results


async def _duckduckgo_search(query: str, num_results: int) -> list[SearchResult]:
    """Search using DuckDuckGo HTML (no API key required)."""
    import httpx

    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        resp = await client.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={"User-Agent": "Mozilla/5.0 (compatible; OpenClaw/1.0)"},
        )
        resp.raise_for_status()
        html = resp.text

    # Simple HTML parsing for DuckDuckGo results
    results: list[SearchResult] = []
    import re
    # Extract result blocks
    blocks = re.findall(
        r'<a[^>]*class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>.*?'
        r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>',
        html, re.DOTALL,
    )
    for i, (url, title, snippet) in enumerate(blocks[:num_results], 1):
        # Clean HTML tags
        clean_title = re.sub(r"<[^>]+>", "", title).strip()
        clean_snippet = re.sub(r"<[^>]+>", "", snippet).strip()
        results.append({
            "title": clean_title,
            "url": url,
            "snippet": clean_snippet,
            "position": i,
        })
    return results


async def _searxng_search(query: str, num_results: int, base_url: str | None = None) -> list[SearchResult]:
    """Search using a SearXNG instance."""
    import httpx

    url = (base_url or "https://searx.be") + "/search"
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            url,
            params={"q": query, "format": "json", "pageno": 1},
        )
        resp.raise_for_status()
        data = resp.json()

    results: list[SearchResult] = []
    for i, item in enumerate(data.get("results", [])[:num_results], 1):
        results.append({
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("content", ""),
            "position": i,
        })
    return results


# =============================================================================
# EXECUTE
# =============================================================================

async def web_search_execute(
    tool_call_id: str,
    args: dict[str, Any],
    *,
    search_fn: WebSearchFn | None = None,
    config: dict[str, Any] | None = None,
) -> ToolResult:
    """Execute the 'web_search' tool."""
    try:
        query = read_string_param(args, "query", required=True, label="query")
    except ValueError as exc:
        return error_result(str(exc))
    if not query:
        return error_result("query is required")

    num_results = read_number_param(args, "num_results", integer=True) or 5
    num_results = max(1, min(num_results, 10))
    provider = read_string_param(args, "provider")

    cfg = config or {}

    try:
        if search_fn:
            results = await search_fn(query, num_results, provider)
        elif provider == "google" or (not provider and cfg.get("default_provider") == "google"):
            results = await _google_search(
                query, num_results,
                api_key=cfg.get("google_api_key"),
                cx=cfg.get("google_cx"),
            )
        elif provider == "searxng" or (not provider and cfg.get("default_provider") == "searxng"):
            results = await _searxng_search(query, num_results, base_url=cfg.get("searxng_url"))
        else:
            # Default to DuckDuckGo (no API key required)
            results = await _duckduckgo_search(query, num_results)
    except Exception as exc:
        log.error("web_search_error", extra={"query": query, "error": str(exc)})
        return error_result(f"Search failed: {exc}")

    if not results:
        return text_result(f"No results found for: {query}", query=query, resultCount=0)

    # Format results as readable text
    lines = [f"Search results for: {query}\n"]
    for r in results:
        lines.append(f"{r['position']}. {r['title']}")
        lines.append(f"   URL: {r['url']}")
        if r.get("snippet"):
            lines.append(f"   {r['snippet']}")
        lines.append("")

    return text_result(
        "\n".join(lines),
        query=query,
        resultCount=len(results),
        provider=provider or "duckduckgo",
    )


# =============================================================================
# TOOL FACTORY
# =============================================================================

def create_web_search_tool(
    search_fn: WebSearchFn | None = None,
    config: dict[str, Any] | None = None,
) -> ToolDefinition:
    """Create the 'web_search' tool definition."""
    async def _execute(tool_call_id: str, args: dict[str, Any]) -> ToolResult:
        return await web_search_execute(tool_call_id, args, search_fn=search_fn, config=config)

    return ToolDefinition(
        name="web_search",
        label="web_search",
        description=WEB_SEARCH_DESCRIPTION,
        parameters=WEB_SEARCH_SCHEMA,
        execute=_execute,
    )
