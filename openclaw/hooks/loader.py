"""Hook loader — Discovers and loads HOOK.md + handler modules.

Reference: src/hooks/loader.ts

Scans directories for HOOK.md files, parses YAML frontmatter to get
event bindings, dynamically imports the handler module, and registers
the handlers with the internal hook system.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import sys
from typing import Any

from .types import HookEntry, HookMetadata, InternalHookHandler
from .registry import register_internal_hook

log = logging.getLogger(__name__)


def load_hooks_from_directory(
    directory: str,
    *,
    source: str = "openclaw-bundled",
) -> list[HookEntry]:
    """Scan a directory for HOOK.md + handler modules and load them.

    Each subdirectory should contain:
      - HOOK.md: YAML frontmatter with events, emoji, etc.
      - handler.py: Module with an async handler(event) function

    Returns list of loaded HookEntry objects.
    """
    entries: list[HookEntry] = []

    if not os.path.isdir(directory):
        return entries

    for entry_name in sorted(os.listdir(directory)):
        entry_dir = os.path.join(directory, entry_name)
        if not os.path.isdir(entry_dir):
            continue

        hook_md_path = os.path.join(entry_dir, "HOOK.md")
        if not os.path.isfile(hook_md_path):
            continue

        try:
            hook_entry = _load_single_hook(entry_dir, hook_md_path, source)
            if hook_entry:
                entries.append(hook_entry)
        except Exception as exc:
            log.error("hook_load_error", extra={
                "dir": entry_dir,
                "error": str(exc),
            })

    return entries


def _load_single_hook(
    hook_dir: str,
    hook_md_path: str,
    source: str,
) -> HookEntry | None:
    """Load a single hook from its directory."""
    # Parse HOOK.md frontmatter
    metadata = _parse_hook_md(hook_md_path)
    name = os.path.basename(hook_dir)

    # Find and import handler
    handler = _import_handler(hook_dir, name)
    if handler is None:
        log.warning("hook_no_handler", extra={"dir": hook_dir})
        return None

    entry = HookEntry(
        name=name,
        description=metadata.get("description", ""),
        source=source,
        file_path=hook_md_path,
        base_dir=hook_dir,
        events=metadata.get("events", []),
        metadata=HookMetadata(
            events=metadata.get("events", []),
            emoji=metadata.get("emoji", ""),
            requires=metadata.get("requires", {}),
        ),
        handler=handler,
    )

    # Register handler for each event
    for event_key in entry.events:
        register_internal_hook(event_key, handler)

    log.info("hook_loaded", extra={
        "name": name,
        "events": entry.events,
        "source": source,
    })

    return entry


def _parse_hook_md(path: str) -> dict[str, Any]:
    """Parse YAML frontmatter from a HOOK.md file.

    Expected format:
    ---
    name: session-memory
    description: ...
    events:
      - command:new
    emoji: 🧠
    ---
    (markdown body)
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
    except OSError:
        return {}

    if not content.startswith("---"):
        return {}

    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}

    frontmatter_text = parts[1].strip()
    if not frontmatter_text:
        return {}

    try:
        import yaml
        data = yaml.safe_load(frontmatter_text)
        if isinstance(data, dict):
            # Normalize events
            events = data.get("events", [])
            if isinstance(events, str):
                data["events"] = [events]
            # Extract openclaw-specific metadata
            openclaw_meta = data.get("metadata", {}).get("openclaw", {})
            if openclaw_meta.get("events"):
                data["events"] = openclaw_meta["events"]
            return data
    except Exception:
        pass

    # Fallback: simple line-by-line parsing
    result: dict[str, Any] = {}
    events: list[str] = []
    for line in frontmatter_text.splitlines():
        line = line.strip()
        if ":" in line and not line.startswith("-"):
            key, _, value = line.partition(":")
            result[key.strip()] = value.strip()
        elif line.startswith("- "):
            events.append(line[2:].strip())

    if events:
        result["events"] = events

    return result


def _import_handler(hook_dir: str, name: str) -> InternalHookHandler | None:
    """Import the handler module from a hook directory."""
    # Try handler.py
    for candidate in ["handler.py", f"{name}.py"]:
        handler_path = os.path.join(hook_dir, candidate)
        if os.path.isfile(handler_path):
            return _load_handler_module(handler_path, name)

    return None


def _load_handler_module(path: str, name: str) -> InternalHookHandler | None:
    """Dynamically import a handler module and extract the handler function."""
    module_name = f"openclaw_hook_{name}"

    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            return None

        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)

        # Look for handler function (various names)
        for attr_name in ["handler", "hook_handler", f"{name}_handler"]:
            handler = getattr(module, attr_name, None)
            if callable(handler):
                return handler

        # If module has a default export (class with __call__)
        default = getattr(module, "default", None)
        if callable(default):
            return default

        return None
    except Exception as exc:
        log.error("handler_import_error", extra={
            "path": path,
            "name": name,
            "error": str(exc),
        })
        return None


def register_bundled_hooks() -> list[HookEntry]:
    """Load and register all bundled hooks.

    This is called during gateway startup.
    """
    from openclaw.hooks.bundled.session_memory import register_session_memory_hook
    from openclaw.hooks.bundled.command_logger import register_command_logger_hook

    register_session_memory_hook()
    register_command_logger_hook()

    log.info("bundled_hooks_registered")

    # Also scan the bundled hooks directory for HOOK.md-based hooks
    bundled_dir = os.path.join(os.path.dirname(__file__), "bundled")
    entries = load_hooks_from_directory(bundled_dir, source="openclaw-bundled")

    return entries
