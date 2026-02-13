"""
Skill Loader: Discover and load skills from filesystem
=========================================================

Skills are loaded from multiple directories in priority order:
  1. Bundled skills (shipped with openclaw-python)
  2. Managed skills (~/.config/openclaw/skills/)
  3. Workspace skills (<workspace>/skills/)

Later sources override earlier ones (by skill name).

Reference:
    reference-repo/src/agents/skills/workspace.ts → loadSkillEntries()
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

from openclaw.skills.types import SkillEntry, SkillMetadata
from openclaw.skills.frontmatter import parse_skill_file
from openclaw.config.paths import get_config_dir
from openclaw.infra import get_logger

log = get_logger("skills.loader")


def load_skills_from_dir(
    directory: str | Path,
    *,
    source: str = "unknown",
) -> list[SkillEntry]:
    """Load all skills from a directory.

    Each subdirectory containing a SKILL.md is loaded as a skill.

    Reference: loadSkillsFromDir() in pi-coding-agent (external library)
    """
    directory = Path(directory)
    if not directory.is_dir():
        return []

    skills: list[SkillEntry] = []

    for entry in sorted(directory.iterdir()):
        if not entry.is_dir():
            continue
        skill_file = entry / "SKILL.md"
        if not skill_file.exists():
            continue

        skill = parse_skill_file(str(skill_file), source=source)
        if skill:
            skills.append(skill)

    log.debug("skills_loaded_from_dir", directory=str(directory), count=len(skills))
    return skills


def load_all_skills(
    *,
    workspace_dir: str | None = None,
    extra_dirs: list[str] | None = None,
) -> list[SkillEntry]:
    """Load skills from all standard directories, merged by name.

    Precedence (later overrides earlier):
      1. Extra dirs (from config)
      2. Bundled (shipped with package)
      3. Managed (~/.config/openclaw/skills/)
      4. Workspace (<workspace>/skills/)

    Reference: loadSkillEntries() in workspace.ts
    """
    skills_by_name: dict[str, SkillEntry] = {}

    # 1. Extra dirs
    for d in (extra_dirs or []):
        for skill in load_skills_from_dir(d, source="extra"):
            skills_by_name[skill.name] = skill

    # 2. Bundled skills (from package data)
    bundled_dir = _get_bundled_dir()
    if bundled_dir:
        for skill in load_skills_from_dir(bundled_dir, source="bundled"):
            skills_by_name[skill.name] = skill

    # 3. Managed skills
    managed_dir = get_config_dir() / "skills"
    for skill in load_skills_from_dir(managed_dir, source="managed"):
        skills_by_name[skill.name] = skill

    # 4. Workspace skills (highest priority)
    if workspace_dir:
        ws_skills_dir = Path(workspace_dir) / "skills"
        for skill in load_skills_from_dir(ws_skills_dir, source="workspace"):
            skills_by_name[skill.name] = skill

    all_skills = list(skills_by_name.values())
    log.info("skills_loaded_total", count=len(all_skills))
    return all_skills


def _get_bundled_dir() -> Path | None:
    """Get the path to bundled skills directory."""
    # Look for skills/ relative to the package
    package_dir = Path(__file__).parent.parent
    bundled = package_dir / "skills"
    if bundled.is_dir():
        return bundled
    return None


def check_skill_eligibility(
    skill: SkillEntry,
    *,
    config: Any = None,
) -> tuple[bool, str]:
    """Check if a skill's requirements are met.

    Reference: shouldIncludeSkill() in config.ts

    Returns:
        (eligible, reason) — eligible is True if the skill can be used,
        reason explains why it's not eligible.
    """
    meta = skill.metadata

    # "always" flag bypasses all checks
    if meta.always:
        return True, "always"

    # OS check
    if meta.os:
        current_os = sys.platform
        os_map = {"darwin": "darwin", "linux": "linux", "win32": "windows"}
        current_normalized = os_map.get(current_os, current_os)
        if current_normalized not in meta.os:
            return False, f"OS mismatch: requires {meta.os}, have {current_normalized}"

    # Required binaries
    reqs = meta.requires
    for bin_name in reqs.bins:
        if shutil.which(bin_name) is None:
            return False, f"Missing binary: {bin_name}"

    # At least one of anyBins
    if reqs.any_bins:
        found = any(shutil.which(b) is not None for b in reqs.any_bins)
        if not found:
            return False, f"Missing any of: {', '.join(reqs.any_bins)}"

    # Required env vars
    for env_var in reqs.env:
        if not os.environ.get(env_var):
            return False, f"Missing env var: {env_var}"

    # Required config paths (simplified check)
    # TODO: Deep config path checking
    # for config_path in reqs.config:
    #     ...

    return True, "ok"


def format_skills_for_prompt(skills: list[SkillEntry]) -> str:
    """Format eligible skills for system prompt injection.

    Reference: buildSkillsSection() in system-prompt.ts

    Returns a markdown section listing available skills.
    """
    if not skills:
        return ""

    lines = [
        "## Skills (mandatory)",
        "",
        "Before replying: scan <available_skills> entries.",
        "- If exactly one skill clearly applies: read its SKILL.md, then follow it.",
        "- If multiple could apply: choose the most specific one, then read/follow it.",
        "- If none clearly apply: do not read any SKILL.md.",
        "Constraints: never read more than one skill up front; only read after selecting.",
        "",
        "<available_skills>",
    ]

    for skill in sorted(skills, key=lambda s: s.name):
        emoji = skill.metadata.emoji or "🔧"
        desc = skill.description or f"{skill.name} skill"
        path = skill.file_path
        lines.append(f"  {emoji} **{skill.name}** — {desc}")
        if path:
            lines.append(f"    Location: `{path}`")

    lines.append("</available_skills>")

    return "\n".join(lines)
