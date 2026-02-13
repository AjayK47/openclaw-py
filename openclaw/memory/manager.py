"""
Memory Manager: High-level memory indexing, search, and management
===================================================================

Provides:
  - MemoryManager: Original Phase 6 implementation with SQLite store,
    embedding providers, sync, search, and file reading
  - MemoryIndexManager: Phase 13 lightweight memory indexing with
    file watching and keyword search (for session memory ingestion)

Reference:
    reference-repo/src/memory/manager.ts
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from openclaw.memory.types import (
    MemoryChunk,
    MemorySearchResult,
    MemoryFileEntry,
    MemoryStatus,
)
from openclaw.memory.store import MemoryStore
from openclaw.memory.chunker import chunk_markdown
from openclaw.memory.embeddings import create_embedding_provider
from openclaw.infra import get_logger

log = get_logger("memory.manager")


# =============================================================================
# ORIGINAL MEMORY MANAGER (Phase 6)
# =============================================================================

class MemoryManager:
    """High-level memory manager using SQLite store and embedding providers.

    Reference: MemoryIndexManager in reference-repo/src/memory/manager.ts

    Features:
      - Scan workspace for memory files (.md)
      - Chunk markdown with overlap
      - Generate embeddings via configured provider
      - Store in SQLite (FTS5 keyword + vector search)
      - Hybrid search (0.7 vector + 0.3 keyword)
      - File reading with line ranges
    """

    def __init__(
        self,
        *,
        workspace_dir: str = "",
        db_path: str = "",
        embedding_provider: str = "dummy",
        memory_subdir: str = "memory",
    ) -> None:
        self._workspace_dir = workspace_dir
        self._db_path = db_path or ":memory:"
        self._embedding_provider_name = embedding_provider
        self._memory_subdir = memory_subdir
        self._store = MemoryStore(self._db_path)
        self._embedder = create_embedding_provider(embedding_provider)
        self._is_started = False
        self._last_sync: float = 0.0

    @property
    def is_started(self) -> bool:
        return self._is_started

    async def start(self) -> None:
        """Start the memory manager (open store)."""
        self._store.open()
        self._is_started = True
        log.info("memory_manager_started", db_path=self._db_path)

    async def stop(self) -> None:
        """Stop the memory manager (close store)."""
        self._store.close()
        self._is_started = False
        log.info("memory_manager_stopped")

    async def sync(self) -> dict[str, int]:
        """Scan workspace for memory files and index them.

        Returns dict with files_added, files_updated, chunks_added counts.
        """
        stats = {"files_added": 0, "files_updated": 0, "chunks_added": 0}

        # Find memory files
        memory_dir = self._workspace_dir
        if not memory_dir:
            return stats

        # Scan for .md files
        for root, _dirs, files in os.walk(memory_dir):
            for filename in files:
                if not filename.endswith(".md"):
                    continue

                filepath = os.path.join(root, filename)
                rel_path = os.path.relpath(filepath, memory_dir)

                # Check if file has changed
                try:
                    stat = os.stat(filepath)
                    file_hash = self._hash_file(filepath)
                except OSError:
                    continue

                existing = self._store.get_file(rel_path)
                if existing and existing.hash == file_hash:
                    continue

                # Read and chunk the file
                try:
                    with open(filepath, "r", encoding="utf-8") as f:
                        content = f.read()
                except OSError:
                    continue

                chunks = chunk_markdown(content, path=rel_path)

                # Generate embeddings
                if self._embedder and chunks:
                    texts = [c.text for c in chunks]
                    embeddings = await self._embedder.embed_batch(texts)
                    for chunk, emb in zip(chunks, embeddings):
                        chunk.embedding = emb

                # Store
                if existing:
                    self._store.remove_file(rel_path)
                    stats["files_updated"] += 1
                else:
                    stats["files_added"] += 1

                self._store.upsert_file(MemoryFileEntry(
                    path=rel_path,
                    source="memory",
                    hash=file_hash,
                    mtime=stat.st_mtime,
                    size=stat.st_size,
                ))

                added = self._store.upsert_chunks(chunks)
                stats["chunks_added"] += added

        self._last_sync = time.time()
        log.info("memory_sync_complete", **stats)
        return stats

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
        max_results: int | None = None,
        min_score: float = 0.1,
    ) -> list[MemorySearchResult]:
        """Search memory using hybrid vector + keyword search."""
        effective_limit = max_results if max_results is not None else limit

        # Keyword search
        keyword_results = self._store.keyword_search(query, max_results=effective_limit * 2)

        # Vector search (if embeddings available)
        vector_results: list[MemorySearchResult] = []
        if self._embedder:
            query_embedding = (await self._embedder.embed_batch([query]))[0]
            vector_results = self._store.vector_search(
                query_embedding, max_results=effective_limit * 2
            )

        # Merge results (0.7 vector + 0.3 keyword)
        seen: dict[str, MemorySearchResult] = {}
        for r in vector_results:
            key = f"{r.path}:{r.start_line}"
            if key not in seen:
                seen[key] = r
                r.score *= 0.7

        for r in keyword_results:
            key = f"{r.path}:{r.start_line}"
            if key in seen:
                seen[key].score += r.score * 0.3
            else:
                r.score *= 0.3
                seen[key] = r

        results = sorted(seen.values(), key=lambda r: r.score, reverse=True)
        return [r for r in results[:effective_limit] if r.score >= min_score]

    async def read_file(
        self,
        path: str,
        *,
        from_line: int | None = None,
        num_lines: int | None = None,
    ) -> dict[str, Any]:
        """Read a file from the workspace, optionally with line range."""
        # Resolve path
        if self._workspace_dir and not os.path.isabs(path):
            full_path = os.path.join(self._workspace_dir, path)
        else:
            full_path = path

        if not os.path.isfile(full_path):
            return {"text": "", "error": f"File not found: {path}"}

        try:
            with open(full_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except OSError as e:
            return {"text": "", "error": str(e)}

        effective_from = from_line if from_line is not None else 1
        if num_lines is not None and num_lines > 0:
            start = max(0, effective_from - 1)
            end = start + num_lines
            selected = lines[start:end]
        else:
            selected = lines

        return {
            "text": "".join(selected),
            "path": path,
            "from_line": effective_from,
            "num_lines": len(selected),
            "total_lines": len(lines),
        }

    def status(self) -> MemoryStatus:
        """Get memory system status."""
        chunk_count = 0
        file_count = 0
        if self._is_started:
            chunk_count = self._store.chunk_count()
            # Count files from the files table
            try:
                if self._store._conn:
                    row = self._store._conn.execute("SELECT COUNT(*) as cnt FROM files").fetchone()
                    file_count = row["cnt"] if row else 0
            except Exception:
                pass

        return MemoryStatus(
            enabled=self._is_started,
            store_path=self._db_path,
            file_count=file_count,
            chunk_count=chunk_count,
            embedding_provider=self._embedding_provider_name,
            last_sync=self._last_sync,
        )

    @staticmethod
    def _hash_file(filepath: str) -> str:
        h = hashlib.sha256()
        with open(filepath, "rb") as f:
            for block in iter(lambda: f.read(8192), b""):
                h.update(block)
        return h.hexdigest()


# =============================================================================
# MEMORY INDEX MANAGER (Phase 13 — Lightweight file-watching indexer)
# =============================================================================

# Default config
DEFAULT_CHUNK_SIZE = 500
DEFAULT_CHUNK_OVERLAP = 50
MAX_FILE_SIZE = 1_000_000  # 1MB


@dataclass
class MemoryIndexChunk:
    """A chunk of indexed memory content (lightweight)."""
    id: str
    file_path: str
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)
    embedding: list[float] | None = None
    score: float = 0.0


@dataclass
class MemoryIndexSearchResult:
    """A search result from the memory index."""
    chunks: list[MemoryIndexChunk]
    query: str
    total_hits: int = 0
    search_time_ms: float = 0.0


class MemoryIndexManager:
    """Lightweight memory indexing with file watching and keyword search.

    Used by the session memory hook system to auto-index transcripts.

    Features:
      - File watching with debounce
      - Text chunking with overlap
      - FTS-like keyword search (in-memory)
      - Optional vector search (with embeddings)
    """

    def __init__(
        self,
        memory_dir: str,
        *,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
        embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
    ) -> None:
        self.memory_dir = memory_dir
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.embed_fn = embed_fn

        self._chunks: list[MemoryIndexChunk] = []
        self._file_hashes: dict[str, str] = {}
        self._dirty = False
        self._watching = False
        self._watch_task: asyncio.Task[None] | None = None
        self._last_sync: float = 0.0

    async def sync(self) -> int:
        """Sync the index with files in the memory directory."""
        if not os.path.isdir(self.memory_dir):
            return 0

        updated = 0
        seen_files: set[str] = set()

        for filename in os.listdir(self.memory_dir):
            if not filename.endswith(".md"):
                continue

            filepath = os.path.join(self.memory_dir, filename)
            if not os.path.isfile(filepath):
                continue

            seen_files.add(filepath)
            file_hash = self._hash_file(filepath)
            if self._file_hashes.get(filepath) == file_hash:
                continue

            try:
                content = self._read_file(filepath)
                if content:
                    self._index_file(filepath, content)
                    self._file_hashes[filepath] = file_hash
                    updated += 1
            except Exception as exc:
                log.error("memory_index_sync_error", file=filepath, error=str(exc))

        # Remove chunks for deleted files
        deleted_files = set(self._file_hashes.keys()) - seen_files
        for filepath in deleted_files:
            self._remove_file(filepath)
            del self._file_hashes[filepath]
            updated += 1

        self._last_sync = time.time()
        self._dirty = False
        return updated

    def _index_file(self, filepath: str, content: str) -> None:
        self._remove_file(filepath)
        metadata = self._parse_frontmatter(content)
        metadata["file_path"] = filepath
        body = self._strip_frontmatter(content)
        chunks = self._chunk_text(body)

        for i, chunk_text in enumerate(chunks):
            chunk_id = f"{filepath}:{i}"
            chunk = MemoryIndexChunk(
                id=chunk_id,
                file_path=filepath,
                content=chunk_text,
                metadata={**metadata, "chunk_index": i},
            )
            self._chunks.append(chunk)

    def _remove_file(self, filepath: str) -> None:
        self._chunks = [c for c in self._chunks if c.file_path != filepath]

    async def search(
        self, query: str, *, limit: int = 10, min_score: float = 0.0
    ) -> MemoryIndexSearchResult:
        start = time.time()
        results = self._keyword_search(query, limit=limit)
        results = [r for r in results if r.score >= min_score]
        elapsed = (time.time() - start) * 1000
        return MemoryIndexSearchResult(
            chunks=results[:limit], query=query,
            total_hits=len(results), search_time_ms=elapsed,
        )

    def _keyword_search(self, query: str, limit: int = 20) -> list[MemoryIndexChunk]:
        query_terms = set(query.lower().split())
        if not query_terms:
            return []
        scored = []
        for chunk in self._chunks:
            content_lower = chunk.content.lower()
            score = 0.0
            for term in query_terms:
                count = content_lower.count(term)
                if count > 0:
                    tf = count / (count + 1.5)
                    idf = 1.0 + len(query_terms) / (1 + len(self._chunks))
                    score += tf * idf
            if score > 0:
                result = MemoryIndexChunk(
                    id=chunk.id, file_path=chunk.file_path,
                    content=chunk.content, metadata=chunk.metadata, score=score,
                )
                scored.append(result)
        scored.sort(key=lambda c: c.score, reverse=True)
        return scored[:limit]

    async def start_watching(self, interval: float = 5.0) -> None:
        if self._watching:
            return
        self._watching = True
        os.makedirs(self.memory_dir, exist_ok=True)

        async def _watch_loop() -> None:
            while self._watching:
                try:
                    await self.sync()
                except Exception as exc:
                    log.error("memory_index_watch_error", error=str(exc))
                await asyncio.sleep(interval)

        self._watch_task = asyncio.create_task(_watch_loop())

    async def stop_watching(self) -> None:
        self._watching = False
        if self._watch_task:
            self._watch_task.cancel()
            try:
                await self._watch_task
            except asyncio.CancelledError:
                pass
            self._watch_task = None

    def _chunk_text(self, text: str) -> list[str]:
        if not text.strip():
            return []
        chunks = []
        start = 0
        while start < len(text):
            end = start + self.chunk_size
            chunk = text[start:end].strip()
            if chunk:
                chunks.append(chunk)
            start = end - self.chunk_overlap
        return chunks

    @staticmethod
    def _read_file(filepath: str) -> str:
        size = os.path.getsize(filepath)
        if size > MAX_FILE_SIZE:
            return ""
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            return f.read()

    @staticmethod
    def _hash_file(filepath: str) -> str:
        h = hashlib.sha256()
        with open(filepath, "rb") as f:
            for block in iter(lambda: f.read(8192), b""):
                h.update(block)
        return h.hexdigest()

    @staticmethod
    def _parse_frontmatter(content: str) -> dict[str, Any]:
        if not content.startswith("---"):
            return {}
        parts = content.split("---", 2)
        if len(parts) < 3:
            return {}
        metadata: dict[str, Any] = {}
        for line in parts[1].strip().splitlines():
            if ":" in line:
                key, _, value = line.partition(":")
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if value:
                    metadata[key] = value
        return metadata

    @staticmethod
    def _strip_frontmatter(content: str) -> str:
        if not content.startswith("---"):
            return content
        parts = content.split("---", 2)
        if len(parts) >= 3:
            return parts[2].strip()
        return content

    @property
    def total_chunks(self) -> int:
        return len(self._chunks)

    @property
    def total_files(self) -> int:
        return len(self._file_hashes)

    @property
    def is_watching(self) -> bool:
        return self._watching

    def stats(self) -> dict[str, Any]:
        return {
            "total_chunks": self.total_chunks,
            "total_files": self.total_files,
            "memory_dir": self.memory_dir,
            "last_sync": self._last_sync,
            "is_watching": self._watching,
            "has_embeddings": self.embed_fn is not None,
        }


# =============================================================================
# MODULE-LEVEL SINGLETONS
# =============================================================================

_memory_manager: MemoryIndexManager | None = None


def get_memory_manager() -> MemoryIndexManager | None:
    """Get the global MemoryIndexManager (if initialized)."""
    return _memory_manager


def init_memory_manager(
    memory_dir: str,
    *,
    embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
) -> MemoryIndexManager:
    """Initialize the global MemoryIndexManager."""
    global _memory_manager
    _memory_manager = MemoryIndexManager(memory_dir, embed_fn=embed_fn)
    return _memory_manager


def reset_memory_manager() -> None:
    """Reset the global MemoryIndexManager (for testing)."""
    global _memory_manager
    _memory_manager = None
