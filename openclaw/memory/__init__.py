"""Memory package — Session memory indexing and search.

Reference: src/memory/ in the reference repo.

Provides:
  - MemoryManager: Full-featured manager with SQLite store, embeddings, hybrid search
  - MemoryIndexManager: Lightweight auto-indexer with file watching and keyword search
"""

from .manager import MemoryManager, MemoryIndexManager, get_memory_manager

__all__ = ["MemoryManager", "MemoryIndexManager", "get_memory_manager"]
