"""Session package — Conversation session management (Phase 2).

Provides:
    - SessionManager: High-level session lifecycle management
    - Session key parsing and building
    - JSONL transcript storage
"""


def __getattr__(name: str):
    """Lazy imports to prevent circular dependencies."""
    if name == "SessionManager":
        from openclaw.session.manager import SessionManager
        return SessionManager
    if name == "SessionEntry":
        from openclaw.session.store import SessionEntry
        return SessionEntry
    if name == "TranscriptMessage":
        from openclaw.session.store import TranscriptMessage
        return TranscriptMessage
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
