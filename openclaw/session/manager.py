"""
Session Manager: High-level session lifecycle management
=========================================================

The SessionManager is the high-level interface for creating, loading,
listing, and managing conversation sessions. It coordinates the session
store (metadata) and transcript storage (JSONL).

Reference:
    reference-repo/src/gateway/session-utils.ts → listSessionsFromStore(), loadSessionEntry()
    reference-repo/src/agents/pi-embedded-runner/history.ts → limitHistoryTurns()
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any

from openclaw.infra import get_logger
from openclaw.session.key import (
    build_session_key,
    classify_session_key,
    is_cron_run_session_key,
    normalize_agent_id,
    parse_agent_session_key,
)
from openclaw.session.store import (
    SessionEntry,
    TranscriptMessage,
    append_to_transcript,
    append_messages_to_transcript,
    delete_session_entry,
    delete_transcript,
    load_session_store,
    overwrite_transcript,
    read_first_user_message,
    read_last_message_preview,
    read_transcript,
    resolve_transcript_path,
    save_session_store,
    upsert_session_entry,
)

log = get_logger("session/manager")


# =============================================================================
# DATA CLASSES
# =============================================================================

DERIVED_TITLE_MAX_LEN = 60


@dataclass
class SessionRow:
    """A session row for listing — combines metadata + derived info.

    Reference: GatewaySessionRow in session-utils.types.ts
    """
    key: str
    kind: str  # "direct" | "group" | "global" | "unknown"
    session_id: str
    display_name: str | None = None
    derived_title: str | None = None
    last_message_preview: str | None = None
    channel: str | None = None
    subject: str | None = None
    updated_at: float | None = None
    created_at: float | None = None
    model_provider: str | None = None
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    message_count: int = 0


@dataclass
class SessionsListResult:
    """Result of listing sessions.

    Reference: SessionsListResult in session-utils.types.ts
    """
    ts: float
    count: int
    sessions: list[SessionRow]


# =============================================================================
# SESSION MANAGER
# =============================================================================

class SessionManager:
    """High-level session management.

    Handles the full lifecycle: create, load, append, list, reset, delete.
    """

    def create_session(
        self,
        session_key: str | None = None,
        *,
        agent_id: str = "main",
        channel: str = "webchat",
        kind: str = "direct",
        peer_id: str = "anonymous",
        display_name: str | None = None,
    ) -> SessionEntry:
        """Create a new session.

        If no session_key is provided, one is built from the components.
        """
        if not session_key:
            session_key = build_session_key(agent_id, channel, kind, peer_id)

        session_id = str(uuid.uuid4())
        now_ms = time.time() * 1000

        entry = SessionEntry(
            session_id=session_id,
            session_key=session_key,
            created_at=now_ms,
            updated_at=now_ms,
            display_name=display_name,
            channel=channel,
            chat_type=kind,
            session_file=resolve_transcript_path(session_id),
        )

        upsert_session_entry(session_key, entry)
        log.info(
            "session_created",
            session_key=session_key,
            session_id=session_id,
        )
        return entry

    def get_or_create_session(
        self,
        session_key: str,
        **create_kwargs: Any,
    ) -> SessionEntry:
        """Get an existing session or create a new one."""
        store = load_session_store()
        existing = store.get(session_key)
        if existing and existing.session_id:
            return existing
        return self.create_session(session_key, **create_kwargs)

    def load_session(self, session_key: str) -> SessionEntry | None:
        """Load session metadata by key."""
        store = load_session_store()
        return store.get(session_key)

    def load_messages(
        self,
        session_key: str,
        *,
        limit_turns: int | None = None,
    ) -> list[TranscriptMessage]:
        """Load conversation messages for a session.

        Args:
            session_key: The session key to look up
            limit_turns: If set, limit to the last N user turns
                         Reference: limitHistoryTurns() in history.ts

        Returns:
            List of TranscriptMessage objects
        """
        entry = self.load_session(session_key)
        if not entry or not entry.session_id:
            return []

        messages = read_transcript(entry.session_id)

        if limit_turns and limit_turns > 0:
            messages = self._limit_history_turns(messages, limit_turns)

        return messages

    def append_message(
        self,
        session_key: str,
        message: TranscriptMessage,
    ) -> None:
        """Append a message to a session's transcript."""
        entry = self.load_session(session_key)
        if not entry or not entry.session_id:
            log.warn("append_to_missing_session", session_key=session_key)
            return

        # Update timestamp
        if not message.ts:
            message.ts = time.time() * 1000

        append_to_transcript(entry.session_id, message)

        # Update entry metadata
        entry.updated_at = time.time() * 1000
        if message.usage:
            entry.input_tokens += message.usage.get("input", 0)
            entry.output_tokens += message.usage.get("output", 0)
            entry.total_tokens = entry.input_tokens + entry.output_tokens
        upsert_session_entry(session_key, entry)

    def append_messages(
        self,
        session_key: str,
        messages: list[TranscriptMessage],
    ) -> None:
        """Append multiple messages to a session's transcript."""
        entry = self.load_session(session_key)
        if not entry or not entry.session_id:
            log.warn("append_to_missing_session", session_key=session_key)
            return

        now_ms = time.time() * 1000
        for msg in messages:
            if not msg.ts:
                msg.ts = now_ms

        append_messages_to_transcript(entry.session_id, messages)

        # Update entry metadata
        entry.updated_at = now_ms
        for msg in messages:
            if msg.usage:
                entry.input_tokens += msg.usage.get("input", 0)
                entry.output_tokens += msg.usage.get("output", 0)
        entry.total_tokens = entry.input_tokens + entry.output_tokens
        upsert_session_entry(session_key, entry)

    def reset_session(self, session_key: str) -> bool:
        """Reset a session — delete transcript but keep the entry.

        Creates a new session ID, effectively starting fresh.
        """
        entry = self.load_session(session_key)
        if not entry:
            return False

        # Delete old transcript
        if entry.session_id:
            delete_transcript(entry.session_id)

        # Create new session ID
        entry.session_id = str(uuid.uuid4())
        entry.updated_at = time.time() * 1000
        entry.input_tokens = 0
        entry.output_tokens = 0
        entry.total_tokens = 0
        entry.summary = None
        entry.session_file = resolve_transcript_path(entry.session_id)

        upsert_session_entry(session_key, entry)
        log.info("session_reset", session_key=session_key, new_id=entry.session_id)
        return True

    def delete_session(self, session_key: str) -> bool:
        """Delete a session and its transcript entirely."""
        entry = self.load_session(session_key)
        if entry and entry.session_id:
            delete_transcript(entry.session_id)
        result = delete_session_entry(session_key)
        if result:
            log.info("session_deleted", session_key=session_key)
        return result

    def list_sessions(
        self,
        *,
        include_global: bool = False,
        include_unknown: bool = False,
        include_derived_titles: bool = True,
        include_last_message: bool = False,
        agent_id: str | None = None,
        search: str | None = None,
        limit: int | None = None,
    ) -> SessionsListResult:
        """List sessions with optional filtering.

        Reference: listSessionsFromStore() in session-utils.ts
        """
        store = load_session_store()
        now = time.time() * 1000

        # Filter sessions
        sessions: list[tuple[str, SessionEntry]] = []
        for key, entry in store.items():
            # Skip cron runs
            if is_cron_run_session_key(key):
                continue
            # Skip global/unknown unless requested
            if not include_global and key == "global":
                continue
            if not include_unknown and key == "unknown":
                continue
            # Filter by agent
            if agent_id:
                parsed = parse_agent_session_key(key)
                if not parsed or normalize_agent_id(parsed.agent_id) != normalize_agent_id(agent_id):
                    continue
            sessions.append((key, entry))

        # Sort by updated_at descending
        sessions.sort(key=lambda x: x[1].updated_at or 0, reverse=True)

        # Search filter
        if search:
            search_lower = search.lower()
            sessions = [
                (k, e) for k, e in sessions
                if any(
                    search_lower in (f or "").lower()
                    for f in [e.display_name, e.label, e.subject, e.session_id, k]
                )
            ]

        # Limit
        if limit and limit > 0:
            sessions = sessions[:limit]

        # Build rows
        rows: list[SessionRow] = []
        for key, entry in sessions:
            derived_title: str | None = None
            last_message: str | None = None

            if entry.session_id:
                if include_derived_titles:
                    derived_title = self._derive_title(entry)
                if include_last_message:
                    last_message = read_last_message_preview(entry.session_id)

            # Count messages
            msg_count = 0
            if entry.session_id:
                msgs = read_transcript(entry.session_id)
                msg_count = len(msgs)

            rows.append(SessionRow(
                key=key,
                kind=classify_session_key(key),
                session_id=entry.session_id,
                display_name=entry.display_name,
                derived_title=derived_title,
                last_message_preview=last_message,
                channel=entry.channel,
                subject=entry.subject,
                updated_at=entry.updated_at,
                created_at=entry.created_at,
                model_provider=entry.model_provider,
                model=entry.model,
                input_tokens=entry.input_tokens,
                output_tokens=entry.output_tokens,
                total_tokens=entry.total_tokens,
                message_count=msg_count,
            ))

        return SessionsListResult(
            ts=now,
            count=len(rows),
            sessions=rows,
        )

    def update_session_model(
        self,
        session_key: str,
        provider: str,
        model: str,
    ) -> None:
        """Update the model info for a session."""
        entry = self.load_session(session_key)
        if entry:
            entry.model_provider = provider
            entry.model = model
            upsert_session_entry(session_key, entry)

    def update_session_summary(
        self,
        session_key: str,
        summary: str,
    ) -> None:
        """Update the compaction summary for a session."""
        entry = self.load_session(session_key)
        if entry:
            entry.summary = summary
            upsert_session_entry(session_key, entry)

    # =========================================================================
    # HELPERS
    # =========================================================================

    def _derive_title(self, entry: SessionEntry) -> str | None:
        """Derive a title for a session.

        Reference: deriveSessionTitle() in session-utils.ts
        Priority: displayName > subject > first user message > session ID prefix
        """
        if entry.display_name and entry.display_name.strip():
            return entry.display_name.strip()

        if entry.subject and entry.subject.strip():
            return entry.subject.strip()

        if entry.session_id:
            first_msg = read_first_user_message(entry.session_id)
            if first_msg:
                # Normalize whitespace and truncate
                normalized = " ".join(first_msg.split())
                if len(normalized) > DERIVED_TITLE_MAX_LEN:
                    cut = normalized[:DERIVED_TITLE_MAX_LEN - 1]
                    last_space = cut.rfind(" ")
                    if last_space > DERIVED_TITLE_MAX_LEN * 0.6:
                        return cut[:last_space] + "…"
                    return cut + "…"
                return normalized

            # Fallback: session ID prefix
            prefix = entry.session_id[:8]
            if entry.updated_at and entry.updated_at > 0:
                from datetime import datetime, timezone

                dt = datetime.fromtimestamp(entry.updated_at / 1000, tz=timezone.utc)
                date_str = dt.strftime("%Y-%m-%d")
                return f"{prefix} ({date_str})"
            return prefix

        return None

    @staticmethod
    def _limit_history_turns(
        messages: list[TranscriptMessage],
        limit: int,
    ) -> list[TranscriptMessage]:
        """Limit to the last N user turns.

        Reference: limitHistoryTurns() in history.ts
        Keeps assistant/tool messages associated with each user turn.
        """
        if limit <= 0 or not messages:
            return messages

        user_count = 0
        last_user_index = len(messages)

        for i in range(len(messages) - 1, -1, -1):
            if messages[i].role == "user":
                user_count += 1
                if user_count > limit:
                    return messages[last_user_index:]
                last_user_index = i

        return messages
