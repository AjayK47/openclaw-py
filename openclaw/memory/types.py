"""
Memory Types: Data structures for the memory system
=====================================================

Reference:
    reference-repo/src/memory/types.ts
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class MemoryChunk:
    """A chunk of text from a memory file, ready for embedding.

    Reference: chunks table schema in memory-schema.ts
    """
    id: str               # Unique chunk ID (hash-based)
    path: str             # Source file relative path
    source: str           # "memory", "session", etc.
    start_line: int       # Start line in source file
    end_line: int         # End line in source file
    text: str             # Chunk text content
    hash: str = ""        # Content hash for cache invalidation
    embedding: list[float] = field(default_factory=list)


@dataclass
class MemorySearchResult:
    """A search result from the memory system.

    Reference: MemorySearchResult in types.ts
    """
    path: str              # Source file path
    start_line: int        # Start line in file
    end_line: int          # End line in file
    score: float           # Combined relevance score (0-1)
    snippet: str           # Text snippet
    source: str = ""       # "memory", "session"
    citation: str = ""     # Citation string for display

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "startLine": self.start_line,
            "endLine": self.end_line,
            "score": round(self.score, 4),
            "snippet": self.snippet[:500],
            "source": self.source,
            "citation": self.citation,
        }


@dataclass
class MemoryFileEntry:
    """A tracked memory file.

    Reference: files table schema in memory-schema.ts
    """
    path: str
    source: str
    hash: str
    mtime: float
    size: int


@dataclass
class MemoryStatus:
    """Status of the memory system."""
    enabled: bool = False
    store_path: str = ""
    file_count: int = 0
    chunk_count: int = 0
    embedding_provider: str = ""
    last_sync: float = 0
