"""
Tests for Phase 6: Skills + Memory
=====================================

Tests cover:
1. Skill types and serialization
2. SKILL.md frontmatter parsing
3. Skill loading from directories
4. Skill registry (load, filter, prompt generation)
5. Skill eligibility checking
6. Memory types
7. Markdown chunking
8. Embeddings (dummy provider)
9. Memory store (SQLite, keyword search, vector search)
10. Memory manager (sync, hybrid search, file reading)
11. Memory tools (memory_search, memory_get)
12. System prompt integration (skills + memory sections)
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


# ============================
# 1. Skill Types
# ============================

class TestSkillTypes:
    """Test skill data structures."""

    def test_skill_entry_creation(self):
        from openclaw.skills.types import SkillEntry, SkillMetadata
        skill = SkillEntry(
            name="github",
            description="GitHub CLI integration",
            body="# GitHub\nUse gh CLI...",
            source="bundled",
        )
        assert skill.name == "github"
        assert skill.description == "GitHub CLI integration"
        assert skill.source == "bundled"

    def test_skill_entry_to_dict(self):
        from openclaw.skills.types import SkillEntry, SkillMetadata
        skill = SkillEntry(
            name="weather",
            description="Get weather",
            metadata=SkillMetadata(emoji="🌤️"),
        )
        d = skill.to_dict()
        assert d["name"] == "weather"
        assert d["emoji"] == "🌤️"

    def test_skill_metadata_defaults(self):
        from openclaw.skills.types import SkillMetadata
        meta = SkillMetadata()
        assert meta.always is False
        assert meta.emoji == ""
        assert meta.os == []
        assert meta.requires.bins == []

    def test_skill_requirements(self):
        from openclaw.skills.types import SkillRequirements
        reqs = SkillRequirements(
            bins=["gh", "git"],
            env=["GITHUB_TOKEN"],
        )
        assert "gh" in reqs.bins
        assert "GITHUB_TOKEN" in reqs.env


# ============================
# 2. Frontmatter Parsing
# ============================

class TestFrontmatterParsing:
    """Test SKILL.md frontmatter parser."""

    def test_parse_simple_skill(self):
        from openclaw.skills.frontmatter import parse_skill_content
        content = """---
name: weather
description: Get current weather
---

# Weather Skill
Use curl to check weather.
"""
        skill = parse_skill_content(content)
        assert skill is not None
        assert skill.name == "weather"
        assert skill.description == "Get current weather"
        assert "Weather Skill" in skill.body

    def test_parse_with_metadata(self):
        from openclaw.skills.frontmatter import parse_skill_content
        content = """---
name: github
description: "GitHub CLI integration"
metadata: { "openclaw": { "emoji": "🐙", "requires": { "bins": ["gh"] } } }
---

# GitHub
"""
        skill = parse_skill_content(content)
        assert skill is not None
        assert skill.name == "github"
        assert skill.metadata.emoji == "🐙"
        assert "gh" in skill.metadata.requires.bins

    def test_parse_with_install_specs(self):
        from openclaw.skills.frontmatter import parse_skill_content
        content = """---
name: github
description: "GitHub CLI"
metadata: { "openclaw": { "requires": { "bins": ["gh"] }, "install": [{ "kind": "brew", "formula": "gh" }] } }
---
"""
        skill = parse_skill_content(content)
        assert skill is not None
        assert len(skill.metadata.install) == 1
        assert skill.metadata.install[0].kind == "brew"
        assert skill.metadata.install[0].formula == "gh"

    def test_parse_invocation_policy(self):
        from openclaw.skills.frontmatter import parse_skill_content
        content = """---
name: internal
description: "Internal skill"
user-invocable: false
disable-model-invocation: true
---
"""
        skill = parse_skill_content(content)
        assert skill is not None
        assert skill.invocation.user_invocable is False
        assert skill.invocation.disable_model_invocation is True

    def test_parse_no_frontmatter(self):
        from openclaw.skills.frontmatter import parse_skill_content
        skill = parse_skill_content("# Just a markdown file\nNo frontmatter.")
        assert skill is None

    def test_parse_no_name(self):
        from openclaw.skills.frontmatter import parse_skill_content
        content = """---
description: No name field
---
"""
        skill = parse_skill_content(content)
        assert skill is None

    def test_parse_with_always_flag(self):
        from openclaw.skills.frontmatter import parse_skill_content
        content = """---
name: core
description: Always-on skill
metadata: { "openclaw": { "always": true } }
---
"""
        skill = parse_skill_content(content)
        assert skill.metadata.always is True

    def test_parse_with_os_restriction(self):
        from openclaw.skills.frontmatter import parse_skill_content
        content = """---
name: macos-only
description: macOS skill
metadata: { "openclaw": { "os": ["darwin"] } }
---
"""
        skill = parse_skill_content(content)
        assert "darwin" in skill.metadata.os

    def test_parse_file(self):
        from openclaw.skills.frontmatter import parse_skill_file
        with tempfile.TemporaryDirectory() as tmp:
            skill_file = Path(tmp) / "SKILL.md"
            skill_file.write_text("""---
name: test-skill
description: A test skill
---

# Test
""")
            skill = parse_skill_file(str(skill_file), source="workspace")
            assert skill is not None
            assert skill.name == "test-skill"
            assert skill.source == "workspace"
            assert skill.file_path == str(skill_file)


# ============================
# 3. Skill Loading
# ============================

class TestSkillLoader:
    """Test skill loading from directories."""

    def test_load_from_directory(self):
        from openclaw.skills.loader import load_skills_from_dir
        with tempfile.TemporaryDirectory() as tmp:
            # Create two skill directories
            for name in ("github", "weather"):
                skill_dir = Path(tmp) / name
                skill_dir.mkdir()
                (skill_dir / "SKILL.md").write_text(f"""---
name: {name}
description: {name} skill
---
# {name}
""")
            skills = load_skills_from_dir(tmp, source="test")
            assert len(skills) == 2
            names = [s.name for s in skills]
            assert "github" in names
            assert "weather" in names

    def test_load_from_empty_dir(self):
        from openclaw.skills.loader import load_skills_from_dir
        with tempfile.TemporaryDirectory() as tmp:
            skills = load_skills_from_dir(tmp)
            assert skills == []

    def test_load_from_nonexistent_dir(self):
        from openclaw.skills.loader import load_skills_from_dir
        skills = load_skills_from_dir("/nonexistent/path")
        assert skills == []

    def test_load_skips_non_skill_dirs(self):
        from openclaw.skills.loader import load_skills_from_dir
        with tempfile.TemporaryDirectory() as tmp:
            # Dir without SKILL.md
            (Path(tmp) / "not-a-skill").mkdir()
            # Dir with SKILL.md
            skill_dir = Path(tmp) / "real-skill"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text("---\nname: real\ndescription: x\n---\n")
            skills = load_skills_from_dir(tmp)
            assert len(skills) == 1


# ============================
# 4. Skill Eligibility
# ============================

class TestSkillEligibility:
    """Test skill requirement checking."""

    def test_always_flag_bypasses(self):
        from openclaw.skills.loader import check_skill_eligibility
        from openclaw.skills.types import SkillEntry, SkillMetadata, SkillRequirements
        skill = SkillEntry(
            name="always-on",
            metadata=SkillMetadata(
                always=True,
                requires=SkillRequirements(bins=["nonexistent_binary"]),
            ),
        )
        eligible, reason = check_skill_eligibility(skill)
        assert eligible is True
        assert reason == "always"

    def test_missing_binary(self):
        from openclaw.skills.loader import check_skill_eligibility
        from openclaw.skills.types import SkillEntry, SkillMetadata, SkillRequirements
        skill = SkillEntry(
            name="needs-bin",
            metadata=SkillMetadata(
                requires=SkillRequirements(bins=["totally_nonexistent_binary_xyz"]),
            ),
        )
        eligible, reason = check_skill_eligibility(skill)
        assert eligible is False
        assert "Missing binary" in reason

    def test_available_binary(self):
        from openclaw.skills.loader import check_skill_eligibility
        from openclaw.skills.types import SkillEntry, SkillMetadata, SkillRequirements
        skill = SkillEntry(
            name="needs-python",
            metadata=SkillMetadata(
                requires=SkillRequirements(bins=["python3"]),
            ),
        )
        eligible, _ = check_skill_eligibility(skill)
        assert eligible is True  # python3 should exist

    def test_missing_env_var(self):
        from openclaw.skills.loader import check_skill_eligibility
        from openclaw.skills.types import SkillEntry, SkillMetadata, SkillRequirements
        skill = SkillEntry(
            name="needs-env",
            metadata=SkillMetadata(
                requires=SkillRequirements(env=["NONEXISTENT_ENV_VAR_XYZ"]),
            ),
        )
        eligible, reason = check_skill_eligibility(skill)
        assert eligible is False
        assert "Missing env var" in reason

    def test_no_requirements(self):
        from openclaw.skills.loader import check_skill_eligibility
        from openclaw.skills.types import SkillEntry
        skill = SkillEntry(name="simple")
        eligible, _ = check_skill_eligibility(skill)
        assert eligible is True


# ============================
# 5. Skill Registry
# ============================

class TestSkillRegistry:
    """Test the central skill registry."""

    def test_load_and_list(self):
        from openclaw.skills.registry import SkillRegistry
        registry = SkillRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            # Skills go under <workspace>/skills/<name>/SKILL.md
            skills_dir = Path(tmp) / "skills"
            skills_dir.mkdir()
            for name in ("a", "b", "c"):
                d = skills_dir / name
                d.mkdir()
                (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name}\n---\n")
            registry.load(workspace_dir=tmp)
            assert len(registry.get_all()) >= 3

    def test_get_eligible(self):
        from openclaw.skills.registry import SkillRegistry
        registry = SkillRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "skills" / "test"
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text("---\nname: test\ndescription: test\n---\n")
            registry.load(workspace_dir=tmp)
            eligible = registry.get_eligible()
            assert any(s.name == "test" for s in eligible)

    def test_get_prompt_section(self):
        from openclaw.skills.registry import SkillRegistry
        registry = SkillRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "skills" / "helper"
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text("---\nname: helper\ndescription: A helper\n---\n")
            registry.load(workspace_dir=tmp)
            prompt = registry.get_prompt_section()
            assert "helper" in prompt
            assert "Skills" in prompt

    def test_status(self):
        from openclaw.skills.registry import SkillRegistry
        registry = SkillRegistry()
        status = registry.status()
        assert "total" in status
        assert "eligible" in status

    def test_format_skills_for_prompt(self):
        from openclaw.skills.loader import format_skills_for_prompt
        from openclaw.skills.types import SkillEntry, SkillMetadata
        skills = [
            SkillEntry(name="github", description="GitHub", metadata=SkillMetadata(emoji="🐙")),
            SkillEntry(name="weather", description="Weather", metadata=SkillMetadata(emoji="🌤️")),
        ]
        prompt = format_skills_for_prompt(skills)
        assert "Skills (mandatory)" in prompt
        assert "github" in prompt
        assert "weather" in prompt
        assert "🐙" in prompt


# ============================
# 6. Memory Types
# ============================

class TestMemoryTypes:
    """Test memory data structures."""

    def test_search_result_to_dict(self):
        from openclaw.memory.types import MemorySearchResult
        r = MemorySearchResult(
            path="MEMORY.md",
            start_line=10,
            end_line=20,
            score=0.85,
            snippet="Important note about...",
            source="memory",
        )
        d = r.to_dict()
        assert d["path"] == "MEMORY.md"
        assert d["score"] == 0.85
        assert d["startLine"] == 10

    def test_memory_chunk(self):
        from openclaw.memory.types import MemoryChunk
        chunk = MemoryChunk(
            id="test:1-10:abc123",
            path="test.md",
            source="memory",
            start_line=1,
            end_line=10,
            text="Hello world",
            hash="abc123",
        )
        assert chunk.id == "test:1-10:abc123"
        assert chunk.text == "Hello world"


# ============================
# 7. Markdown Chunking
# ============================

class TestMarkdownChunker:
    """Test markdown text chunking."""

    def test_chunk_simple_text(self):
        from openclaw.memory.chunker import chunk_markdown
        text = "# Title\n\nSome content here.\n\nMore content."
        chunks = chunk_markdown(text, path="test.md")
        assert len(chunks) >= 1
        assert chunks[0].path == "test.md"

    def test_chunk_empty_text(self):
        from openclaw.memory.chunker import chunk_markdown
        assert chunk_markdown("") == []
        assert chunk_markdown("   ") == []

    def test_chunk_respects_headings(self):
        from openclaw.memory.chunker import chunk_markdown
        text = """# Section 1
Content for section 1.

## Section 2
Content for section 2.

## Section 3
Content for section 3.
"""
        chunks = chunk_markdown(text, path="test.md")
        assert len(chunks) >= 2  # At least split by headings

    def test_chunk_has_line_numbers(self):
        from openclaw.memory.chunker import chunk_markdown
        text = "# Title\nLine 2\nLine 3\nLine 4"
        chunks = chunk_markdown(text, path="test.md")
        assert chunks[0].start_line >= 1
        assert chunks[0].end_line >= chunks[0].start_line

    def test_chunk_has_unique_ids(self):
        from openclaw.memory.chunker import chunk_markdown
        text = "# A\nContent A\n\n# B\nContent B"
        chunks = chunk_markdown(text, path="test.md")
        ids = [c.id for c in chunks]
        assert len(ids) == len(set(ids))  # All unique

    def test_chunk_large_text(self):
        from openclaw.memory.chunker import chunk_markdown
        # Create a large document that should be split
        text = "# Big Doc\n\n" + "\n\n".join(
            f"Paragraph {i}: " + "word " * 200 for i in range(20)
        )
        chunks = chunk_markdown(text, path="big.md", chunk_size=100)
        assert len(chunks) > 1  # Should be split into multiple chunks


# ============================
# 8. Embeddings
# ============================

class TestEmbeddings:
    """Test embedding providers."""

    @pytest.mark.asyncio
    async def test_dummy_embedding(self):
        from openclaw.memory.embeddings import DummyEmbedding
        provider = DummyEmbedding(dimensions=128)
        assert provider.id == "dummy"
        assert provider.dimensions == 128
        emb = await provider.embed_query("hello world")
        assert len(emb) == 128
        assert all(-1 <= v <= 1 for v in emb)

    @pytest.mark.asyncio
    async def test_dummy_batch(self):
        from openclaw.memory.embeddings import DummyEmbedding
        provider = DummyEmbedding(dimensions=64)
        results = await provider.embed_batch(["hello", "world", "test"])
        assert len(results) == 3
        assert all(len(r) == 64 for r in results)

    @pytest.mark.asyncio
    async def test_dummy_deterministic(self):
        from openclaw.memory.embeddings import DummyEmbedding
        provider = DummyEmbedding()
        emb1 = await provider.embed_query("same text")
        emb2 = await provider.embed_query("same text")
        assert emb1 == emb2  # Deterministic

    @pytest.mark.asyncio
    async def test_dummy_different_texts(self):
        from openclaw.memory.embeddings import DummyEmbedding
        provider = DummyEmbedding()
        emb1 = await provider.embed_query("hello")
        emb2 = await provider.embed_query("world")
        assert emb1 != emb2  # Different texts → different embeddings

    def test_create_provider_dummy(self):
        from openclaw.memory.embeddings import create_embedding_provider
        provider = create_embedding_provider("dummy")
        assert provider.id == "dummy"


# ============================
# 9. Memory Store
# ============================

class TestMemoryStore:
    """Test SQLite memory store."""

    def test_open_close(self):
        from openclaw.memory.store import MemoryStore
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "test.sqlite")
            store.open()
            assert store.chunk_count() == 0
            store.close()

    def test_upsert_file(self):
        from openclaw.memory.store import MemoryStore
        from openclaw.memory.types import MemoryFileEntry
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "test.sqlite")
            store.open()
            store.upsert_file(MemoryFileEntry(
                path="MEMORY.md", source="memory", hash="abc", mtime=100, size=500,
            ))
            files = store.list_files()
            assert len(files) == 1
            assert files[0].path == "MEMORY.md"
            store.close()

    def test_upsert_chunks(self):
        from openclaw.memory.store import MemoryStore
        from openclaw.memory.types import MemoryChunk
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "test.sqlite")
            store.open()
            chunks = [
                MemoryChunk(id="c1", path="test.md", source="memory",
                           start_line=1, end_line=5, text="Hello world", hash="h1"),
                MemoryChunk(id="c2", path="test.md", source="memory",
                           start_line=6, end_line=10, text="Goodbye world", hash="h2"),
            ]
            count = store.upsert_chunks(chunks)
            assert count == 2
            assert store.chunk_count() == 2
            store.close()

    def test_keyword_search(self):
        from openclaw.memory.store import MemoryStore
        from openclaw.memory.types import MemoryChunk
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "test.sqlite")
            store.open()
            chunks = [
                MemoryChunk(id="c1", path="a.md", source="memory",
                           start_line=1, end_line=5, text="Python is great for data science"),
                MemoryChunk(id="c2", path="b.md", source="memory",
                           start_line=1, end_line=5, text="JavaScript is great for web"),
            ]
            store.upsert_chunks(chunks)
            results = store.keyword_search("Python data")
            assert len(results) >= 1
            assert results[0].path == "a.md"
            store.close()

    def test_vector_search(self):
        from openclaw.memory.store import MemoryStore
        from openclaw.memory.types import MemoryChunk
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "test.sqlite")
            store.open()
            chunks = [
                MemoryChunk(id="c1", path="a.md", source="memory",
                           start_line=1, end_line=5, text="Python",
                           embedding=[1.0, 0.0, 0.0]),
                MemoryChunk(id="c2", path="b.md", source="memory",
                           start_line=1, end_line=5, text="JavaScript",
                           embedding=[0.0, 1.0, 0.0]),
            ]
            store.upsert_chunks(chunks)
            results = store.vector_search(
                [1.0, 0.0, 0.0],  # Should match c1
                max_results=5,
            )
            assert len(results) >= 1
            assert results[0].path == "a.md"
            assert results[0].score > 0.9  # Very similar
            store.close()

    def test_remove_file_removes_chunks(self):
        from openclaw.memory.store import MemoryStore
        from openclaw.memory.types import MemoryChunk, MemoryFileEntry
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "test.sqlite")
            store.open()
            store.upsert_file(MemoryFileEntry(path="a.md", source="m", hash="h", mtime=0, size=0))
            store.upsert_chunks([
                MemoryChunk(id="c1", path="a.md", source="m", start_line=1, end_line=1, text="x"),
            ])
            assert store.chunk_count() == 1
            store.remove_file("a.md")
            assert store.chunk_count() == 0
            store.close()


# ============================
# 10. Memory Manager
# ============================

class TestMemoryManager:
    """Test the high-level memory manager."""

    @pytest.mark.asyncio
    async def test_start_stop(self):
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            mgr = MemoryManager(db_path=str(Path(tmp) / "mem.sqlite"))
            await mgr.start()
            assert mgr.is_started is True
            await mgr.stop()
            assert mgr.is_started is False

    @pytest.mark.asyncio
    async def test_sync_and_search(self):
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            # Create memory file
            (Path(tmp) / "MEMORY.md").write_text("""# Project Notes

## Architecture
The system uses Python with FastAPI for the gateway.

## Decisions
We chose SQLite for memory storage because it's serverless.
""")
            mgr = MemoryManager(
                workspace_dir=tmp,
                db_path=str(Path(tmp) / "mem.sqlite"),
                embedding_provider="dummy",
            )
            await mgr.start()
            stats = await mgr.sync()
            assert stats["files_added"] >= 1
            assert stats["chunks_added"] >= 1

            # Search
            results = await mgr.search("SQLite storage", min_score=0.0)
            assert len(results) >= 1
            await mgr.stop()

    @pytest.mark.asyncio
    async def test_read_file(self):
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "MEMORY.md").write_text("Line 1\nLine 2\nLine 3\nLine 4\n")
            mgr = MemoryManager(workspace_dir=tmp, db_path=str(Path(tmp) / "mem.sqlite"))
            await mgr.start()
            result = await mgr.read_file("MEMORY.md")
            assert "Line 1" in result["text"]
            await mgr.stop()

    @pytest.mark.asyncio
    async def test_read_file_with_range(self):
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "MEMORY.md").write_text("Line 1\nLine 2\nLine 3\nLine 4\n")
            mgr = MemoryManager(workspace_dir=tmp, db_path=str(Path(tmp) / "mem.sqlite"))
            await mgr.start()
            result = await mgr.read_file("MEMORY.md", from_line=2, num_lines=2)
            assert "Line 2" in result["text"]
            await mgr.stop()

    @pytest.mark.asyncio
    async def test_status(self):
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            mgr = MemoryManager(db_path=str(Path(tmp) / "mem.sqlite"))
            await mgr.start()
            status = mgr.status()
            assert status.enabled is True
            assert "dummy" in status.embedding_provider or "local" in status.embedding_provider
            await mgr.stop()

    @pytest.mark.asyncio
    async def test_sync_idempotent(self):
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "MEMORY.md").write_text("# Test\nContent here.")
            mgr = MemoryManager(
                workspace_dir=tmp,
                db_path=str(Path(tmp) / "mem.sqlite"),
                embedding_provider="dummy",
            )
            await mgr.start()
            stats1 = await mgr.sync()
            stats2 = await mgr.sync()
            assert stats1["files_added"] >= 1
            assert stats2["files_added"] == 0  # Already synced
            await mgr.stop()


# ============================
# 11. Memory Tools
# ============================

class TestMemoryTools:
    """Test memory agent tools."""

    @pytest.mark.asyncio
    async def test_create_memory_tools(self):
        from openclaw.memory.tools import create_memory_tools
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            mgr = MemoryManager(db_path=str(Path(tmp) / "mem.sqlite"))
            await mgr.start()
            tools = create_memory_tools(mgr)
            assert len(tools) == 2
            names = [t.name for t in tools]
            assert "memory_search" in names
            assert "memory_get" in names
            await mgr.stop()

    @pytest.mark.asyncio
    async def test_memory_search_tool(self):
        from openclaw.memory.tools import create_memory_tools
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "MEMORY.md").write_text("# Notes\nPython is great.\n")
            mgr = MemoryManager(
                workspace_dir=tmp,
                db_path=str(Path(tmp) / "mem.sqlite"),
                embedding_provider="dummy",
            )
            await mgr.start()
            await mgr.sync()
            tools = create_memory_tools(mgr)
            search = next(t for t in tools if t.name == "memory_search")
            result = await search.execute({"query": "Python", "min_score": 0})
            assert result is not None
            await mgr.stop()

    @pytest.mark.asyncio
    async def test_memory_get_tool(self):
        from openclaw.memory.tools import create_memory_tools
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "MEMORY.md").write_text("Line 1\nLine 2\n")
            mgr = MemoryManager(
                workspace_dir=tmp,
                db_path=str(Path(tmp) / "mem.sqlite"),
            )
            await mgr.start()
            tools = create_memory_tools(mgr)
            get_tool = next(t for t in tools if t.name == "memory_get")
            result = await get_tool.execute({"path": str(Path(tmp) / "MEMORY.md")})
            assert result is not None
            await mgr.stop()

    def test_tool_schemas_valid(self):
        from openclaw.memory.tools import create_memory_tools
        from openclaw.memory.manager import MemoryManager
        with tempfile.TemporaryDirectory() as tmp:
            mgr = MemoryManager(db_path=str(Path(tmp) / "mem.sqlite"))
            mgr._store.open()
            tools = create_memory_tools(mgr)
            for tool in tools:
                schema = tool.to_llm_schema()
                assert schema["type"] == "function"
                assert "function" in schema
            mgr._store.close()


# ============================
# 12. System Prompt Integration
# ============================

class TestPromptIntegration:
    """Test skills and memory injection into system prompt."""

    def test_build_skills_section(self):
        from openclaw.agent.prompt import build_skills_section
        section = build_skills_section("## Skills\n- test skill")
        assert "Skills" in section
        assert "test skill" in section

    def test_build_skills_section_empty(self):
        from openclaw.agent.prompt import build_skills_section
        assert build_skills_section(None) == ""
        assert build_skills_section("") == ""

    def test_build_memory_section_with_tools(self):
        from openclaw.agent.prompt import build_memory_section
        section = build_memory_section("Some memory", has_memory_tools=True)
        assert "Memory Recall" in section
        assert "memory_search" in section
        assert "Some memory" in section

    def test_build_memory_section_without_tools(self):
        from openclaw.agent.prompt import build_memory_section
        section = build_memory_section("Some memory", has_memory_tools=False)
        assert "memory_search" not in section
        assert "Some memory" in section

    def test_system_prompt_includes_skills(self):
        from openclaw.agent.prompt import build_system_prompt
        prompt = build_system_prompt(
            skills_prompt="## Skills (mandatory)\n- github: GitHub CLI",
        )
        assert "Skills (mandatory)" in prompt
        assert "github" in prompt

    def test_system_prompt_includes_memory_tools(self):
        from openclaw.agent.prompt import build_system_prompt
        prompt = build_system_prompt(has_memory_tools=True)
        assert "Memory Recall" in prompt
        assert "memory_search" in prompt
