"""Session memory hook — Auto-index transcripts into memory on /new.

Reference: src/hooks/bundled/session-memory/handler.ts

When a user sends /new (creating a new session), this hook:
1. Reads the previous session's transcript
2. Generates a descriptive slug via the LLM
3. Writes a summary markdown file to <workspace>/memory/
4. The memory system's file watcher auto-indexes it

This enables the agent to recall past conversations through
the memory search tool.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from typing import Any

from openclaw.hooks.types import InternalHookEvent

log = logging.getLogger(__name__)

# Default config
DEFAULT_MAX_MESSAGES = 15
MEMORY_DIR_NAME = "memory"


async def session_memory_handler(event: InternalHookEvent) -> None:
    """Handle command:new events to save session transcripts to memory.

    Reference: handler() in session-memory/handler.ts
    """
    # Only handle /new commands
    if event.action != "new":
        return

    context = event.context
    previous_session_key = context.get("previous_session_key", "")
    workspace_dir = context.get("workspace_dir", "")

    if not previous_session_key or not workspace_dir:
        log.debug("session_memory_skip_no_context", extra={
            "has_key": bool(previous_session_key),
            "has_workspace": bool(workspace_dir),
        })
        return

    try:
        await _ingest_session(previous_session_key, workspace_dir, context)
    except Exception as exc:
        log.error("session_memory_ingestion_error", extra={
            "session_key": previous_session_key,
            "error": str(exc),
        })


async def _ingest_session(
    session_key: str,
    workspace_dir: str,
    context: dict[str, Any],
) -> None:
    """Read a session transcript and write it to the memory directory."""
    from openclaw.session.manager import get_session_manager

    mgr = get_session_manager()
    if mgr is None:
        return

    # Load the previous session's messages
    max_messages = context.get("max_messages", DEFAULT_MAX_MESSAGES)
    messages = mgr.load_messages(session_key, limit_turns=max_messages)

    if not messages or len(messages) < 2:
        log.debug("session_memory_skip_short", extra={
            "session_key": session_key,
            "message_count": len(messages) if messages else 0,
        })
        return

    # Build conversation text
    conversation_lines = []
    for msg in messages:
        role = getattr(msg, "role", "unknown")
        content = getattr(msg, "content", "") or ""
        if isinstance(content, str) and content.strip():
            # Truncate very long messages
            truncated = content[:2000] + "..." if len(content) > 2000 else content
            conversation_lines.append(f"**{role.capitalize()}**: {truncated}")

    if not conversation_lines:
        return

    conversation_text = "\n\n".join(conversation_lines)

    # Generate a slug from the conversation
    slug = _generate_slug(conversation_lines)

    # Build the memory markdown file
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H:%M")

    content = f"""---
title: "{slug}"
session_key: "{session_key}"
date: "{date_str}"
time: "{time_str}"
message_count: {len(messages)}
---

# Session: {slug}

**Date**: {date_str} {time_str}
**Session**: `{session_key}`
**Messages**: {len(messages)}

## Conversation

{conversation_text}
"""

    # Write to memory directory
    memory_dir = os.path.join(workspace_dir, MEMORY_DIR_NAME)
    os.makedirs(memory_dir, exist_ok=True)

    # Sanitize filename
    safe_slug = "".join(c if c.isalnum() or c in "-_ " else "" for c in slug)
    safe_slug = safe_slug.strip().replace(" ", "-").lower()[:60]
    filename = f"{date_str}-{safe_slug or 'session'}.md"
    filepath = os.path.join(memory_dir, filename)

    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content)

    log.info("session_memory_saved", extra={
        "session_key": session_key,
        "filepath": filepath,
        "message_count": len(messages),
        "slug": slug,
    })


def _generate_slug(conversation_lines: list[str]) -> str:
    """Generate a descriptive slug from conversation content.

    Simple heuristic: extract key words from the first user message.
    A production version would use the LLM for better slugs.
    """
    # Find the first user message
    for line in conversation_lines:
        if line.startswith("**User**:"):
            text = line.replace("**User**:", "").strip()
            # Take first 8 meaningful words
            words = [w for w in text.split() if len(w) > 2][:8]
            if words:
                return " ".join(words)

    return f"session-{int(time.time())}"


def register_session_memory_hook() -> None:
    """Register the session memory hook for command:new events."""
    from openclaw.hooks.registry import register_internal_hook
    register_internal_hook("command:new", session_memory_handler)
    log.info("session_memory_hook_registered")
