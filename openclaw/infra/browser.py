"""Browser accessibility — Snapshots & AI-powered interaction.

Reference: Browser-based accessibility snapshots and AI interaction.

Provides:
  - Page accessibility snapshot (DOM → simplified tree)
  - Element extraction / annotation
  - AI-powered interaction planning (click, type, scroll targets)
  - Chrome extension relay protocol
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)


@dataclass
class AccessibilityNode:
    """A node in the accessibility snapshot tree."""
    role: str = ""
    name: str = ""
    value: str = ""
    description: str = ""
    children: list[AccessibilityNode] = field(default_factory=list)
    bounds: dict[str, float] = field(default_factory=dict)  # x, y, width, height
    interactive: bool = False
    ref: str = ""  # Unique reference for interaction


@dataclass
class AccessibilitySnapshot:
    """Full accessibility snapshot of a page."""
    url: str = ""
    title: str = ""
    root: AccessibilityNode | None = None
    node_count: int = 0
    interactive_count: int = 0
    timestamp: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "node_count": self.node_count,
            "interactive_count": self.interactive_count,
        }


@dataclass
class InteractionTarget:
    """A target for AI-powered interaction."""
    action: str  # click, type, scroll, select
    ref: str
    value: str = ""
    description: str = ""
    confidence: float = 1.0


class BrowserAccessibility:
    """Browser accessibility snapshot and interaction engine.

    Can work with:
    - Playwright (local browser control)
    - Chrome DevTools Protocol (CDP)
    - Chrome extension relay (remote browser)
    """

    def __init__(self) -> None:
        self._browser: Any = None
        self._page: Any = None

    async def take_snapshot(self, page: Any = None) -> AccessibilitySnapshot:
        """Take an accessibility snapshot of a page.

        Args:
            page: A Playwright page object, or None to use the stored page.

        Returns: AccessibilitySnapshot
        """
        target_page = page or self._page
        if target_page is None:
            return AccessibilitySnapshot()

        try:
            # Get accessibility tree from Playwright
            tree = await target_page.accessibility.snapshot()
            if tree is None:
                return AccessibilitySnapshot(
                    url=target_page.url,
                    title=await target_page.title(),
                )

            root = _parse_a11y_tree(tree)
            node_count = _count_nodes(root)
            interactive_count = _count_interactive(root)

            import time
            return AccessibilitySnapshot(
                url=target_page.url,
                title=await target_page.title(),
                root=root,
                node_count=node_count,
                interactive_count=interactive_count,
                timestamp=time.time(),
            )
        except Exception as exc:
            log.debug("snapshot_error", extra={"error": str(exc)})
            return AccessibilitySnapshot()

    async def find_interactive_elements(self, page: Any = None) -> list[AccessibilityNode]:
        """Find all interactive elements in the page."""
        snapshot = await self.take_snapshot(page)
        if not snapshot.root:
            return []
        return _collect_interactive(snapshot.root)

    def plan_interactions(
        self,
        goal: str,
        snapshot: AccessibilitySnapshot,
    ) -> list[InteractionTarget]:
        """Plan interaction steps to achieve a goal.

        This is a simplified planner that matches goals to interactive elements.
        In production, this would use an LLM to generate the plan.
        """
        if not snapshot.root:
            return []

        targets: list[InteractionTarget] = []
        interactive = _collect_interactive(snapshot.root)

        goal_lower = goal.lower()

        for node in interactive:
            name_lower = (node.name or "").lower()
            role = node.role.lower()

            # Simple keyword matching
            if any(word in name_lower for word in goal_lower.split()):
                if role in ("button", "link", "menuitem"):
                    targets.append(InteractionTarget(
                        action="click",
                        ref=node.ref,
                        description=f"Click {node.role}: {node.name}",
                    ))
                elif role in ("textbox", "searchbox", "combobox"):
                    targets.append(InteractionTarget(
                        action="type",
                        ref=node.ref,
                        value=goal,
                        description=f"Type into {node.role}: {node.name}",
                    ))
                elif role == "checkbox":
                    targets.append(InteractionTarget(
                        action="click",
                        ref=node.ref,
                        description=f"Toggle {node.name}",
                    ))

        return targets

    def set_page(self, page: Any) -> None:
        """Set the current page for snapshot/interaction."""
        self._page = page


class ChromeExtensionRelay:
    """Chrome extension relay — Receive accessibility data from a browser extension.

    Protocol: WebSocket connection from Chrome extension → gateway.
    Extension sends page snapshots, gateway sends interaction commands.
    """

    def __init__(self) -> None:
        self._connections: dict[str, Any] = {}
        self._snapshots: dict[str, AccessibilitySnapshot] = {}

    async def handle_message(self, tab_id: str, message: dict[str, Any]) -> dict[str, Any]:
        """Handle an incoming message from the Chrome extension."""
        msg_type = message.get("type", "")

        if msg_type == "snapshot":
            tree_data = message.get("tree", {})
            root = _parse_a11y_tree(tree_data) if tree_data else None
            snapshot = AccessibilitySnapshot(
                url=message.get("url", ""),
                title=message.get("title", ""),
                root=root,
                node_count=_count_nodes(root) if root else 0,
                interactive_count=_count_interactive(root) if root else 0,
            )
            self._snapshots[tab_id] = snapshot
            return {"type": "ack", "status": "ok"}

        elif msg_type == "ping":
            return {"type": "pong"}

        return {"type": "error", "message": f"Unknown message type: {msg_type}"}

    def get_snapshot(self, tab_id: str) -> AccessibilitySnapshot | None:
        return self._snapshots.get(tab_id)

    @property
    def connected_tabs(self) -> int:
        return len(self._connections)


# ── Helpers ──────────────────────────────────────────────

def _parse_a11y_tree(data: dict[str, Any], ref_counter: list[int] | None = None) -> AccessibilityNode:
    """Parse a Playwright/CDP accessibility tree into our node format."""
    if ref_counter is None:
        ref_counter = [0]

    ref_counter[0] += 1
    role = data.get("role", "")
    interactive = role in (
        "button", "link", "textbox", "searchbox", "combobox",
        "checkbox", "radio", "menuitem", "tab", "slider", "switch",
    )

    node = AccessibilityNode(
        role=role,
        name=data.get("name", ""),
        value=data.get("value", ""),
        description=data.get("description", ""),
        interactive=interactive,
        ref=f"e{ref_counter[0]}",
    )

    for child_data in data.get("children", []):
        if isinstance(child_data, dict):
            node.children.append(_parse_a11y_tree(child_data, ref_counter))

    return node


def _count_nodes(node: AccessibilityNode) -> int:
    return 1 + sum(_count_nodes(c) for c in node.children)


def _count_interactive(node: AccessibilityNode) -> int:
    count = 1 if node.interactive else 0
    return count + sum(_count_interactive(c) for c in node.children)


def _collect_interactive(node: AccessibilityNode) -> list[AccessibilityNode]:
    result: list[AccessibilityNode] = []
    if node.interactive:
        result.append(node)
    for child in node.children:
        result.extend(_collect_interactive(child))
    return result
