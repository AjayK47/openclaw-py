"""
Browser Session: Playwright browser lifecycle management
=========================================================

Manages a Chromium browser instance via Playwright:
  - Launch/connect to Chrome
  - Tab management (open, close, focus, list)
  - Page element ref tracking for snapshot→act consistency
  - Screenshot and snapshot capture

Reference:
    reference-repo/src/browser/pw-session.ts → ConnectedBrowser
    reference-repo/src/browser/server-context.ts → ProfileContext
    reference-repo/src/browser/chrome.ts → launchChrome()
"""

from __future__ import annotations

import asyncio
from typing import Any

from openclaw.infra import get_logger

log = get_logger("browser.session")


class BrowserSession:
    """Manages a Playwright browser session.

    Reference: pw-session.ts — cached ConnectedBrowser singleton

    The session lazily connects to or launches a Chromium browser
    and provides methods for page interaction.
    """

    def __init__(self, *, headless: bool = True) -> None:
        self._headless = headless
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._started = False

    @property
    def is_started(self) -> bool:
        return self._started

    @property
    def page(self) -> Any:
        """Get the current active page (Playwright Page object)."""
        return self._page

    async def start(self) -> None:
        """Launch the browser and create initial page.

        Reference: ensureBrowserAvailable() in server-context.ts
        """
        if self._started:
            return

        try:
            from playwright.async_api import async_playwright

            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=self._headless,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                ],
            )
            self._context = await self._browser.new_context(
                viewport={"width": 1280, "height": 720},
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
            )
            self._page = await self._context.new_page()
            self._started = True

            log.info("browser_started", headless=self._headless)

        except ImportError:
            raise RuntimeError(
                "Playwright is not installed. Install with: "
                "pip install openclaw-python[browser] && playwright install chromium"
            )
        except Exception as e:
            log.error("browser_start_error", error=str(e))
            raise

    async def stop(self) -> None:
        """Close the browser and clean up."""
        if self._browser:
            try:
                await self._browser.close()
            except Exception:
                pass
        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception:
                pass
        self._started = False
        self._browser = None
        self._context = None
        self._page = None
        log.info("browser_stopped")

    async def ensure_page(self) -> Any:
        """Ensure a page is available, starting browser if needed."""
        if not self._started:
            await self.start()
        if self._page is None or self._page.is_closed():
            self._page = await self._context.new_page()
        return self._page

    # ── Navigation ─────────────────────────────────────────────────

    async def navigate(self, url: str, *, wait_until: str = "load") -> dict[str, Any]:
        """Navigate to a URL.

        Reference: POST /navigate in routes/agent.snapshot.ts
        """
        page = await self.ensure_page()
        try:
            response = await page.goto(url, wait_until=wait_until, timeout=30000)
            return {
                "url": page.url,
                "title": await page.title(),
                "status": response.status if response else None,
            }
        except Exception as e:
            return {"url": url, "error": str(e)}

    # ── Snapshots ──────────────────────────────────────────────────

    async def snapshot(self, *, selector: str | None = None) -> str:
        """Get an accessibility snapshot of the page.

        Returns a text representation of the page's accessibility tree,
        useful for the agent to understand page structure.

        Reference: GET /snapshot in routes/agent.snapshot.ts
        """
        page = await self.ensure_page()
        try:
            if selector:
                element = page.locator(selector)
                return await element.evaluate(
                    "el => el.innerText || el.textContent || ''"
                )
            return await page.accessibility.snapshot() or "Empty page"
        except Exception as e:
            return f"Snapshot error: {e}"

    async def get_text_content(self) -> str:
        """Get the text content of the page body."""
        page = await self.ensure_page()
        try:
            return await page.inner_text("body")
        except Exception:
            return ""

    # ── Screenshots ────────────────────────────────────────────────

    async def screenshot(
        self,
        *,
        full_page: bool = False,
        path: str | None = None,
    ) -> bytes:
        """Take a screenshot.

        Reference: POST /screenshot in routes/agent.snapshot.ts
        """
        page = await self.ensure_page()
        return await page.screenshot(full_page=full_page, path=path)

    # ── Interactions ───────────────────────────────────────────────

    async def click(self, selector: str, **kwargs: Any) -> dict[str, Any]:
        """Click an element.

        Reference: "click" kind in routes/agent.act.ts
        """
        page = await self.ensure_page()
        try:
            await page.click(selector, timeout=10000, **kwargs)
            return {"ok": True, "action": "click", "selector": selector}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def type_text(
        self,
        selector: str,
        text: str,
        *,
        submit: bool = False,
    ) -> dict[str, Any]:
        """Type text into an element.

        Reference: "type" kind in routes/agent.act.ts
        """
        page = await self.ensure_page()
        try:
            await page.fill(selector, text)
            if submit:
                await page.press(selector, "Enter")
            return {"ok": True, "action": "type", "selector": selector}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def press_key(self, key: str) -> dict[str, Any]:
        """Press a keyboard key.

        Reference: "press" kind in routes/agent.act.ts
        """
        page = await self.ensure_page()
        try:
            await page.keyboard.press(key)
            return {"ok": True, "action": "press", "key": key}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def hover(self, selector: str) -> dict[str, Any]:
        """Hover over an element."""
        page = await self.ensure_page()
        try:
            await page.hover(selector, timeout=10000)
            return {"ok": True, "action": "hover", "selector": selector}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def scroll(
        self,
        *,
        direction: str = "down",
        amount: int = 300,
        selector: str | None = None,
    ) -> dict[str, Any]:
        """Scroll the page or an element."""
        page = await self.ensure_page()
        try:
            delta_x = 0
            delta_y = amount if direction == "down" else -amount
            if direction == "right":
                delta_x = amount
                delta_y = 0
            elif direction == "left":
                delta_x = -amount
                delta_y = 0

            if selector:
                element = page.locator(selector)
                await element.scroll_into_view_if_needed()
            else:
                await page.mouse.wheel(delta_x, delta_y)

            return {"ok": True, "action": "scroll", "direction": direction}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def evaluate(self, expression: str) -> Any:
        """Evaluate JavaScript in the page context.

        Reference: "evaluate" kind in routes/agent.act.ts
        """
        page = await self.ensure_page()
        try:
            return await page.evaluate(expression)
        except Exception as e:
            return {"error": str(e)}

    # ── Tab Management ─────────────────────────────────────────────

    async def list_tabs(self) -> list[dict[str, str]]:
        """List all open tabs/pages.

        Reference: GET /tabs in routes/tabs.ts
        """
        if not self._context:
            return []
        pages = self._context.pages
        tabs = []
        for i, page in enumerate(pages):
            tabs.append({
                "index": str(i),
                "url": page.url,
                "title": await page.title(),
                "active": page == self._page,
            })
        return tabs

    async def new_tab(self, url: str = "about:blank") -> dict[str, Any]:
        """Open a new tab."""
        if not self._context:
            return {"error": "Browser not started"}
        page = await self._context.new_page()
        self._page = page
        if url != "about:blank":
            await page.goto(url)
        return {"url": page.url, "title": await page.title()}

    async def close_tab(self, index: int | None = None) -> dict[str, Any]:
        """Close a tab by index (or current tab)."""
        if not self._context:
            return {"error": "Browser not started"}
        pages = self._context.pages
        if index is not None and 0 <= index < len(pages):
            target = pages[index]
        else:
            target = self._page

        if target:
            await target.close()
            # Switch to another page
            remaining = self._context.pages
            self._page = remaining[0] if remaining else None
            return {"ok": True}
        return {"error": "No page to close"}

    async def wait_for(
        self,
        *,
        selector: str | None = None,
        text: str | None = None,
        timeout_ms: int = 30000,
    ) -> dict[str, Any]:
        """Wait for a condition on the page.

        Reference: "wait" kind in routes/agent.act.ts
        """
        page = await self.ensure_page()
        try:
            if selector:
                await page.wait_for_selector(selector, timeout=timeout_ms)
            elif text:
                await page.wait_for_function(
                    f"document.body.innerText.includes('{text}')",
                    timeout=timeout_ms,
                )
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}
