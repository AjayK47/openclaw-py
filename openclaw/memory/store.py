"""
Memory Store: SQLite-based storage for memory chunks and embeddings
=====================================================================

Schema:
  - files: tracked source files (path, hash, mtime)
  - chunks: text chunks with embeddings (id, path, text, embedding)
  - chunks_fts: FTS5 virtual table for full-text search

Reference:
    reference-repo/src/memory/memory-schema.ts
    reference-repo/src/memory/sqlite.ts
"""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from typing import Any

from openclaw.memory.types import MemoryChunk, MemorySearchResult, MemoryFileEntry
from openclaw.infra import get_logger

log = get_logger("memory.store")


class MemoryStore:
    """SQLite-based memory storage with FTS5 keyword search.

    Reference: memory-schema.ts + manager.ts store operations

    Note: We use FTS5 for keyword search and Python-side cosine
    similarity for vector search (no sqlite-vec dependency).
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._conn: sqlite3.Connection | None = None

    @property
    def db_path(self) -> str:
        return self._db_path

    def open(self) -> None:
        """Open the database and create schema."""
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path)
        self._conn.row_factory = sqlite3.Row
        self._create_schema()

    def close(self) -> None:
        """Close the database."""
        if self._conn:
            self._conn.close()
            self._conn = None

    def _create_schema(self) -> None:
        """Create database tables.

        Reference: memory-schema.ts → createMemorySchema()
        """
        assert self._conn is not None
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS files (
                path TEXT PRIMARY KEY,
                source TEXT NOT NULL DEFAULT 'memory',
                hash TEXT NOT NULL DEFAULT '',
                mtime REAL NOT NULL DEFAULT 0,
                size INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS chunks (
                id TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'memory',
                start_line INTEGER NOT NULL DEFAULT 0,
                end_line INTEGER NOT NULL DEFAULT 0,
                text TEXT NOT NULL DEFAULT '',
                hash TEXT NOT NULL DEFAULT '',
                embedding TEXT NOT NULL DEFAULT '[]',
                updated_at REAL NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path);
        """)

        # FTS5 table for keyword search
        try:
            self._conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts
                USING fts5(text, id UNINDEXED, path UNINDEXED,
                    content=chunks, content_rowid=rowid)
            """)
        except sqlite3.OperationalError:
            # FTS5 might not be available
            log.debug("fts5_not_available")

        self._conn.commit()

    # ── File tracking ──────────────────────────────────────────────

    def upsert_file(self, entry: MemoryFileEntry) -> None:
        """Track a memory file."""
        assert self._conn is not None
        self._conn.execute(
            """INSERT OR REPLACE INTO files (path, source, hash, mtime, size)
               VALUES (?, ?, ?, ?, ?)""",
            (entry.path, entry.source, entry.hash, entry.mtime, entry.size),
        )
        self._conn.commit()

    def get_file(self, path: str) -> MemoryFileEntry | None:
        """Get a tracked file by path."""
        assert self._conn is not None
        row = self._conn.execute(
            "SELECT * FROM files WHERE path = ?", (path,)
        ).fetchone()
        if not row:
            return None
        return MemoryFileEntry(
            path=row["path"], source=row["source"],
            hash=row["hash"], mtime=row["mtime"], size=row["size"],
        )

    def list_files(self) -> list[MemoryFileEntry]:
        """List all tracked files."""
        assert self._conn is not None
        rows = self._conn.execute("SELECT * FROM files").fetchall()
        return [MemoryFileEntry(
            path=r["path"], source=r["source"],
            hash=r["hash"], mtime=r["mtime"], size=r["size"],
        ) for r in rows]

    def remove_file(self, path: str) -> None:
        """Remove a file and its chunks."""
        assert self._conn is not None
        self._conn.execute("DELETE FROM chunks WHERE path = ?", (path,))
        self._conn.execute("DELETE FROM files WHERE path = ?", (path,))
        self._conn.commit()

    # ── Chunk management ───────────────────────────────────────────

    def upsert_chunks(self, chunks: list[MemoryChunk]) -> int:
        """Insert or update chunks."""
        assert self._conn is not None
        import time
        now = time.time()
        count = 0

        for chunk in chunks:
            embedding_json = json.dumps(chunk.embedding) if chunk.embedding else "[]"
            self._conn.execute(
                """INSERT OR REPLACE INTO chunks
                   (id, path, source, start_line, end_line, text, hash, embedding, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (chunk.id, chunk.path, chunk.source, chunk.start_line,
                 chunk.end_line, chunk.text, chunk.hash, embedding_json, now),
            )
            count += 1

        # Rebuild FTS index
        try:
            self._conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
        except sqlite3.OperationalError:
            pass

        self._conn.commit()
        return count

    def get_chunks_for_path(self, path: str) -> list[MemoryChunk]:
        """Get all chunks for a file path."""
        assert self._conn is not None
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE path = ?", (path,)
        ).fetchall()
        return [self._row_to_chunk(r) for r in rows]

    def get_all_chunks(self) -> list[MemoryChunk]:
        """Get all chunks."""
        assert self._conn is not None
        rows = self._conn.execute("SELECT * FROM chunks").fetchall()
        return [self._row_to_chunk(r) for r in rows]

    def chunk_count(self) -> int:
        """Count total chunks."""
        assert self._conn is not None
        row = self._conn.execute("SELECT COUNT(*) as cnt FROM chunks").fetchone()
        return row["cnt"] if row else 0

    # ── Search ─────────────────────────────────────────────────────

    def keyword_search(
        self,
        query: str,
        *,
        max_results: int = 10,
    ) -> list[MemorySearchResult]:
        """Full-text keyword search using FTS5.

        Reference: FTS5 search in hybrid.ts
        """
        assert self._conn is not None

        try:
            # Build FTS5 query (simple: join words with OR)
            words = query.split()
            fts_query = " OR ".join(w for w in words if w.strip())

            rows = self._conn.execute(
                """SELECT c.id, c.path, c.source, c.start_line, c.end_line, c.text,
                          rank
                   FROM chunks_fts fts
                   JOIN chunks c ON c.id = fts.id
                   WHERE chunks_fts MATCH ?
                   ORDER BY rank
                   LIMIT ?""",
                (fts_query, max_results),
            ).fetchall()

            results = []
            for r in rows:
                # Normalize BM25 rank to 0-1 score
                score = min(1.0, max(0.0, -r["rank"] / 20.0))
                results.append(MemorySearchResult(
                    path=r["path"],
                    start_line=r["start_line"],
                    end_line=r["end_line"],
                    score=score,
                    snippet=r["text"][:500],
                    source=r["source"],
                    citation=f"{r['path']}#L{r['start_line']}",
                ))
            return results

        except sqlite3.OperationalError:
            # FTS5 not available — fallback to LIKE
            return self._like_search(query, max_results=max_results)

    def vector_search(
        self,
        query_embedding: list[float],
        *,
        max_results: int = 10,
        min_score: float = 0.0,
    ) -> list[MemorySearchResult]:
        """Vector similarity search using cosine distance.

        Computed in Python (no sqlite-vec dependency required).
        Reference: sqlite-vec search in manager.ts
        """
        assert self._conn is not None

        rows = self._conn.execute(
            "SELECT id, path, source, start_line, end_line, text, embedding FROM chunks"
        ).fetchall()

        scored = []
        for r in rows:
            try:
                stored_embedding = json.loads(r["embedding"])
                if not stored_embedding:
                    continue
                score = _cosine_similarity(query_embedding, stored_embedding)
                if score >= min_score:
                    scored.append((score, r))
            except (json.JSONDecodeError, ValueError):
                continue

        # Sort by score descending
        scored.sort(key=lambda x: x[0], reverse=True)

        results = []
        for score, r in scored[:max_results]:
            results.append(MemorySearchResult(
                path=r["path"],
                start_line=r["start_line"],
                end_line=r["end_line"],
                score=score,
                snippet=r["text"][:500],
                source=r["source"],
                citation=f"{r['path']}#L{r['start_line']}",
            ))

        return results

    def _like_search(
        self,
        query: str,
        *,
        max_results: int = 10,
    ) -> list[MemorySearchResult]:
        """Fallback keyword search using LIKE."""
        assert self._conn is not None
        words = query.split()[:5]
        conditions = " AND ".join(f"text LIKE ?" for _ in words)
        params = [f"%{w}%" for w in words]

        rows = self._conn.execute(
            f"""SELECT id, path, source, start_line, end_line, text
                FROM chunks WHERE {conditions} LIMIT ?""",
            params + [max_results],
        ).fetchall()

        return [
            MemorySearchResult(
                path=r["path"],
                start_line=r["start_line"],
                end_line=r["end_line"],
                score=0.5,
                snippet=r["text"][:500],
                source=r["source"],
                citation=f"{r['path']}#L{r['start_line']}",
            )
            for r in rows
        ]

    def _row_to_chunk(self, row: Any) -> MemoryChunk:
        """Convert a DB row to a MemoryChunk."""
        embedding = []
        try:
            embedding = json.loads(row["embedding"])
        except (json.JSONDecodeError, ValueError):
            pass
        return MemoryChunk(
            id=row["id"],
            path=row["path"],
            source=row["source"],
            start_line=row["start_line"],
            end_line=row["end_line"],
            text=row["text"],
            hash=row["hash"],
            embedding=embedding,
        )


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two vectors."""
    if len(a) != len(b) or not a:
        return 0.0

    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))

    if norm_a == 0 or norm_b == 0:
        return 0.0

    return dot / (norm_a * norm_b)
