"""
Markdown Chunker: Split markdown files into embeddable chunks
================================================================

Splits markdown text into overlapping chunks suitable for embedding.
Respects heading boundaries and paragraph breaks.

Reference:
    reference-repo/src/memory/internal.ts → chunkMarkdown()
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from openclaw.memory.types import MemoryChunk

# Default chunking parameters (from reference)
DEFAULT_CHUNK_TOKENS = 400      # ~400 tokens per chunk
DEFAULT_OVERLAP_TOKENS = 80     # ~80 tokens overlap
CHARS_PER_TOKEN = 4             # Approximate chars per token


def chunk_markdown(
    text: str,
    *,
    path: str = "",
    source: str = "memory",
    chunk_size: int = DEFAULT_CHUNK_TOKENS,
    overlap: int = DEFAULT_OVERLAP_TOKENS,
) -> list[MemoryChunk]:
    """Split markdown text into overlapping chunks.

    Reference: chunkMarkdown() in internal.ts

    Strategy:
    1. Split by headings (## markers)
    2. If a section is too long, split by paragraphs
    3. If a paragraph is too long, split by sentences
    4. Apply overlap between consecutive chunks
    """
    if not text or not text.strip():
        return []

    max_chars = chunk_size * CHARS_PER_TOKEN
    overlap_chars = overlap * CHARS_PER_TOKEN

    lines = text.split("\n")
    chunks: list[MemoryChunk] = []

    # Split into sections by headings
    sections = _split_by_headings(lines)

    for section_lines, start_line in sections:
        section_text = "\n".join(section_lines)

        if len(section_text) <= max_chars:
            # Section fits in one chunk
            chunk = _make_chunk(
                section_text,
                path=path,
                source=source,
                start_line=start_line,
                end_line=start_line + len(section_lines) - 1,
            )
            chunks.append(chunk)
        else:
            # Split large section into smaller chunks
            sub_chunks = _split_section(
                section_lines,
                start_line=start_line,
                max_chars=max_chars,
                overlap_chars=overlap_chars,
                path=path,
                source=source,
            )
            chunks.extend(sub_chunks)

    return chunks


def _split_by_headings(lines: list[str]) -> list[tuple[list[str], int]]:
    """Split lines into sections based on markdown headings.

    Returns list of (section_lines, start_line_number).
    """
    sections: list[tuple[list[str], int]] = []
    current_lines: list[str] = []
    current_start = 1  # 1-indexed

    for i, line in enumerate(lines):
        line_num = i + 1
        if re.match(r"^#{1,3}\s", line) and current_lines:
            # New heading → save current section
            sections.append((current_lines, current_start))
            current_lines = [line]
            current_start = line_num
        else:
            current_lines.append(line)

    # Save last section
    if current_lines:
        sections.append((current_lines, current_start))

    return sections


def _split_section(
    lines: list[str],
    *,
    start_line: int,
    max_chars: int,
    overlap_chars: int,
    path: str,
    source: str,
) -> list[MemoryChunk]:
    """Split a large section into overlapping chunks."""
    chunks: list[MemoryChunk] = []

    # Split by paragraphs (blank lines)
    paragraphs: list[tuple[list[str], int]] = []
    current_para: list[str] = []
    para_start = start_line

    for i, line in enumerate(lines):
        if line.strip() == "" and current_para:
            paragraphs.append((current_para, para_start))
            current_para = []
            para_start = start_line + i + 1
        else:
            if not current_para:
                para_start = start_line + i
            current_para.append(line)

    if current_para:
        paragraphs.append((current_para, para_start))

    # Accumulate paragraphs into chunks
    chunk_lines: list[str] = []
    chunk_start = start_line

    for para_lines, para_start_line in paragraphs:
        para_text = "\n".join(para_lines)
        current_text = "\n".join(chunk_lines)

        if len(current_text) + len(para_text) + 1 > max_chars and chunk_lines:
            # Save current chunk
            chunk = _make_chunk(
                "\n".join(chunk_lines),
                path=path,
                source=source,
                start_line=chunk_start,
                end_line=chunk_start + len(chunk_lines) - 1,
            )
            chunks.append(chunk)

            # Apply overlap: keep last N chars from previous chunk
            overlap_text = "\n".join(chunk_lines)
            if len(overlap_text) > overlap_chars:
                overlap_text = overlap_text[-overlap_chars:]
                chunk_lines = overlap_text.split("\n")
            chunk_start = para_start_line

        chunk_lines.extend(para_lines)
        if not chunk_lines:
            chunk_start = para_start_line

    # Save remaining
    if chunk_lines:
        chunk = _make_chunk(
            "\n".join(chunk_lines),
            path=path,
            source=source,
            start_line=chunk_start,
            end_line=chunk_start + len(chunk_lines) - 1,
        )
        chunks.append(chunk)

    return chunks


def _make_chunk(
    text: str,
    *,
    path: str,
    source: str,
    start_line: int,
    end_line: int,
) -> MemoryChunk:
    """Create a MemoryChunk with a content-based ID."""
    content_hash = hashlib.sha256(text.encode()).hexdigest()[:16]
    chunk_id = f"{path}:{start_line}-{end_line}:{content_hash}"

    return MemoryChunk(
        id=chunk_id,
        path=path,
        source=source,
        start_line=start_line,
        end_line=end_line,
        text=text,
        hash=content_hash,
    )
