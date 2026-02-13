"""
Session Store: JSONL-based persistent conversation storage
===========================================================

Sessions are stored as JSONL (JSON Lines) files — one JSON object per line.
This is the same format used by the reference implementation.

WHY JSONL?
    - Append-only: new messages are appended, never rewriting the whole file
    - Crash-safe: partial writes only lose the last line, not the whole file
    - Streamable: can read messages one-by-one without loading all into memory
    - Simple: each line is a valid JSON object

Storage layout:
    ~/.openclaw-py/sessions/
    ├── sessions.json           ← Session metadata store (all session entries)
    └── transcripts/
        ├── <sessionId>.jsonl   ← Conversation transcript
        └── ...

Each JSONL line is a message:
    {"role": "user", "content": "Hello!", "ts": 1707758400000}
    {"role": "assistant", "content": "Hi there!", "ts": 1707758401234}
    {"role": "assistant", "content": "...", "tool_calls": [...], "ts": ...}
    {"role": "tool", "tool_call_id": "...", "content": "...", "ts": ...}

Reference:
    reference-repo/src/gateway/session-utils.fs.ts → readSessionMessages()
    reference-repo/src/config/sessions.ts          → loadSessionStore()
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

from openclaw.infra import get_logger

log = get_logger("session/store")


# =============================================================================
# DATA CLASSES
# =============================================================================

@dataclass
class SessionEntry:
    """Metadata for a single session.

    Reference: SessionEntry type in config/sessions.ts
    """
    session_id: str
    session_key: str
    created_at: float = 0.0  # epoch ms
    updated_at: float = 0.0  # epoch ms
    display_name: str | None = None
    subject: str | None = None
    label: str | None = None
    channel: str | None = None
    chat_type: str | None = None  # "direct" | "group" | "channel"
    session_file: str | None = None  # path to transcript JSONL
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    model_provider: str | None = None
    model: str | None = None
    thinking_level: str | None = None
    summary: str | None = None  # compaction summary


@dataclass
class TranscriptMessage:
    """A single message in a conversation transcript."""
    role: str  # "user" | "assistant" | "system" | "tool"
    content: str | Any = ""
    ts: float = 0.0  # epoch ms
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None  # tool name for tool results
    usage: dict[str, int] | None = None
    finish_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to a dict for JSON serialization."""
        d: dict[str, Any] = {
            "role": self.role,
            "content": self.content,
            "ts": self.ts or time.time() * 1000,
        }
        if self.tool_calls:
            d["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            d["tool_call_id"] = self.tool_call_id
        if self.name:
            d["name"] = self.name
        if self.usage:
            d["usage"] = self.usage
        if self.finish_reason:
            d["finish_reason"] = self.finish_reason
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TranscriptMessage:
        """Create from a dict (parsed from JSONL)."""
        return cls(
            role=data.get("role", "user"),
            content=data.get("content", ""),
            ts=data.get("ts", 0),
            tool_calls=data.get("tool_calls", []),
            tool_call_id=data.get("tool_call_id"),
            name=data.get("name"),
            usage=data.get("usage"),
            finish_reason=data.get("finish_reason"),
        )

    def to_llm_message(self) -> dict[str, Any]:
        """Convert to the format expected by LLMs (role + content + tool_calls)."""
        msg: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            msg["tool_call_id"] = self.tool_call_id
        if self.name:
            msg["name"] = self.name
        return msg


# =============================================================================
# SESSION STORE — metadata index
# =============================================================================

def _resolve_store_dir() -> str:
    """Get the sessions storage directory."""
    env_dir = os.environ.get("OPENCLAW_SESSIONS_DIR", "").strip()
    if env_dir:
        return os.path.expanduser(env_dir)
    home = os.path.expanduser("~")
    return os.path.join(home, ".openclaw-py", "sessions")


def _resolve_store_path() -> str:
    """Get the path to the session metadata store JSON file."""
    return os.path.join(_resolve_store_dir(), "sessions.json")


def _resolve_transcripts_dir() -> str:
    """Get the transcripts directory."""
    return os.path.join(_resolve_store_dir(), "transcripts")


def load_session_store() -> dict[str, SessionEntry]:
    """Load the session metadata store from disk.

    Reference: loadSessionStore() in config/sessions.ts
    """
    store_path = _resolve_store_path()
    if not os.path.isfile(store_path):
        return {}

    try:
        with open(store_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        log.warn("session_store_load_error", path=store_path, error=str(e))
        return {}

    store: dict[str, SessionEntry] = {}
    for key, entry_data in data.items():
        store[key] = SessionEntry(
            session_id=entry_data.get("sessionId", ""),
            session_key=key,
            created_at=entry_data.get("createdAt", 0),
            updated_at=entry_data.get("updatedAt", 0),
            display_name=entry_data.get("displayName"),
            subject=entry_data.get("subject"),
            label=entry_data.get("label"),
            channel=entry_data.get("channel"),
            chat_type=entry_data.get("chatType"),
            session_file=entry_data.get("sessionFile"),
            input_tokens=entry_data.get("inputTokens", 0),
            output_tokens=entry_data.get("outputTokens", 0),
            total_tokens=entry_data.get("totalTokens", 0),
            model_provider=entry_data.get("modelProvider"),
            model=entry_data.get("model"),
            thinking_level=entry_data.get("thinkingLevel"),
            summary=entry_data.get("summary"),
        )
    return store


def save_session_store(store: dict[str, SessionEntry]) -> None:
    """Save the session metadata store to disk."""
    store_path = _resolve_store_path()
    os.makedirs(os.path.dirname(store_path), exist_ok=True)

    data: dict[str, dict[str, Any]] = {}
    for key, entry in store.items():
        data[key] = {
            "sessionId": entry.session_id,
            "createdAt": entry.created_at,
            "updatedAt": entry.updated_at,
            "displayName": entry.display_name,
            "subject": entry.subject,
            "label": entry.label,
            "channel": entry.channel,
            "chatType": entry.chat_type,
            "sessionFile": entry.session_file,
            "inputTokens": entry.input_tokens,
            "outputTokens": entry.output_tokens,
            "totalTokens": entry.total_tokens,
            "modelProvider": entry.model_provider,
            "model": entry.model,
            "thinkingLevel": entry.thinking_level,
            "summary": entry.summary,
        }

    with open(store_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    log.debug("session_store_saved", path=store_path, count=len(data))


def upsert_session_entry(session_key: str, entry: SessionEntry) -> None:
    """Insert or update a session entry in the store."""
    store = load_session_store()
    store[session_key] = entry
    save_session_store(store)


def delete_session_entry(session_key: str) -> bool:
    """Delete a session entry from the store. Returns True if found and deleted."""
    store = load_session_store()
    if session_key in store:
        del store[session_key]
        save_session_store(store)
        return True
    return False


# =============================================================================
# TRANSCRIPT STORAGE — JSONL read/write
# =============================================================================

def resolve_transcript_path(session_id: str) -> str:
    """Get the JSONL transcript file path for a session.

    Reference: resolveSessionTranscriptCandidates() in session-utils.fs.ts
    """
    transcripts_dir = _resolve_transcripts_dir()
    return os.path.join(transcripts_dir, f"{session_id}.jsonl")


def read_transcript(session_id: str) -> list[TranscriptMessage]:
    """Read all messages from a session transcript JSONL file.

    Reference: readSessionMessages() in session-utils.fs.ts
    """
    path = resolve_transcript_path(session_id)
    if not os.path.isfile(path):
        return []

    messages: list[TranscriptMessage] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line_num, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    messages.append(TranscriptMessage.from_dict(data))
                except json.JSONDecodeError:
                    log.warn(
                        "transcript_parse_error",
                        session_id=session_id,
                        line=line_num,
                    )
    except OSError as e:
        log.error("transcript_read_error", session_id=session_id, error=str(e))

    return messages


def append_to_transcript(session_id: str, message: TranscriptMessage) -> None:
    """Append a single message to a session transcript.

    This is append-only — we never rewrite the file, just add lines.
    """
    path = resolve_transcript_path(session_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    line = json.dumps(message.to_dict(), ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)


def append_messages_to_transcript(
    session_id: str,
    messages: list[TranscriptMessage],
) -> None:
    """Append multiple messages to a session transcript."""
    if not messages:
        return

    path = resolve_transcript_path(session_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    lines = [
        json.dumps(msg.to_dict(), ensure_ascii=False) + "\n"
        for msg in messages
    ]
    with open(path, "a", encoding="utf-8") as f:
        f.writelines(lines)


def overwrite_transcript(session_id: str, messages: list[TranscriptMessage]) -> None:
    """Overwrite a transcript with a new set of messages.

    Used after compaction — replaces old messages with summary + recent.
    """
    path = resolve_transcript_path(session_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    lines = [
        json.dumps(msg.to_dict(), ensure_ascii=False) + "\n"
        for msg in messages
    ]
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)

    log.debug(
        "transcript_overwritten",
        session_id=session_id,
        message_count=len(messages),
    )


def delete_transcript(session_id: str) -> bool:
    """Delete a session transcript file. Returns True if it existed."""
    path = resolve_transcript_path(session_id)
    if os.path.isfile(path):
        os.remove(path)
        log.info("transcript_deleted", session_id=session_id)
        return True
    return False


def read_first_user_message(session_id: str) -> str | None:
    """Read the first user message from a transcript (used for title derivation).

    Reference: readFirstUserMessageFromTranscript() in session-utils.fs.ts
    """
    path = resolve_transcript_path(session_id)
    if not os.path.isfile(path):
        return None

    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    if data.get("role") == "user":
                        content = data.get("content", "")
                        if isinstance(content, str) and content.strip():
                            return content.strip()
                except json.JSONDecodeError:
                    continue
    except OSError:
        pass

    return None


def read_last_message_preview(session_id: str, max_len: int = 200) -> str | None:
    """Read a preview of the last message in a transcript.

    Reference: readLastMessagePreviewFromTranscript() in session-utils.fs.ts
    """
    path = resolve_transcript_path(session_id)
    if not os.path.isfile(path):
        return None

    last_content: str | None = None
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    content = data.get("content", "")
                    if isinstance(content, str) and content.strip():
                        last_content = content.strip()
                except json.JSONDecodeError:
                    continue
    except OSError:
        pass

    if last_content and len(last_content) > max_len:
        return last_content[:max_len - 1] + "…"
    return last_content
