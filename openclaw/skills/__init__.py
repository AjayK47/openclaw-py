"""
Skills Platform: Skill discovery, loading, and management
===========================================================

Skills are Markdown-based knowledge packs the agent can read on demand.
Each skill is a directory with a SKILL.md that has YAML frontmatter.

The agent sees a list of skill names + descriptions in its system prompt,
then reads the full SKILL.md at runtime using the file read tool.

Reference:
    reference-repo/src/agents/skills/workspace.ts
    reference-repo/src/agents/skills/types.ts
    reference-repo/skills/ (52 bundled skills)
"""

from openclaw.skills.types import SkillEntry, SkillMetadata, SkillRequirements
from openclaw.skills.loader import load_skills_from_dir, load_all_skills
from openclaw.skills.registry import SkillRegistry, get_skill_registry
from openclaw.skills.frontmatter import parse_skill_file

__all__ = [
    "SkillEntry",
    "SkillMetadata",
    "SkillRequirements",
    "load_skills_from_dir",
    "load_all_skills",
    "SkillRegistry",
    "get_skill_registry",
    "parse_skill_file",
]
