"""
Browser Control: Playwright-based web browsing for the agent
=============================================================

Provides tools for the agent to:
  - Navigate web pages
  - Take screenshots
  - Get accessibility snapshots
  - Click, type, hover, scroll
  - Manage browser sessions

Reference:
    reference-repo/src/browser/ (83 files)
    reference-repo/src/browser/pw-session.ts
    reference-repo/src/browser/pw-tools-core.*.ts
"""

from openclaw.browser.session import BrowserSession
from openclaw.browser.tools import create_browser_tools

__all__ = ["BrowserSession", "create_browser_tools"]
