"""
Skill Registry: Central management for loaded skills
======================================================

Provides:
  - Skill storage and lookup
  - Eligibility filtering
  - Prompt section generation
  - Skill commands mapping

Reference:
    reference-repo/src/agents/skills/workspace.ts
"""

from __future__ import annotations

from typing import Any

from openclaw.skills.types import SkillEntry
from openclaw.skills.loader import (
    load_all_skills,
    check_skill_eligibility,
    format_skills_for_prompt,
)
from openclaw.infra import get_logger

log = get_logger("skills.registry")

# Global singleton
_registry: SkillRegistry | None = None


class SkillRegistry:
    """Central registry for all loaded skills.

    Reference: Skill workspace management in workspace.ts
    """

    def __init__(self) -> None:
        self._skills: dict[str, SkillEntry] = {}
        self._eligible: dict[str, SkillEntry] = {}

    def load(
        self,
        *,
        workspace_dir: str | None = None,
        extra_dirs: list[str] | None = None,
        config: Any = None,
    ) -> int:
        """Load all skills and check eligibility.

        Returns the number of eligible skills.
        """
        all_skills = load_all_skills(
            workspace_dir=workspace_dir,
            extra_dirs=extra_dirs,
        )

        self._skills.clear()
        self._eligible.clear()

        for skill in all_skills:
            self._skills[skill.name] = skill
            eligible, reason = check_skill_eligibility(skill, config=config)
            if eligible:
                self._eligible[skill.name] = skill
            else:
                log.debug("skill_ineligible", name=skill.name, reason=reason)

        log.info(
            "skill_registry_loaded",
            total=len(self._skills),
            eligible=len(self._eligible),
        )
        return len(self._eligible)

    def get(self, name: str) -> SkillEntry | None:
        """Get a skill by name."""
        return self._skills.get(name)

    def get_eligible(self) -> list[SkillEntry]:
        """Get all eligible skills."""
        return list(self._eligible.values())

    def get_all(self) -> list[SkillEntry]:
        """Get all loaded skills (including ineligible)."""
        return list(self._skills.values())

    def get_prompt_section(self) -> str:
        """Build the skills section for the system prompt.

        Only includes eligible, model-invocable skills.
        """
        prompt_skills = [
            s for s in self._eligible.values()
            if not s.invocation.disable_model_invocation
        ]
        return format_skills_for_prompt(prompt_skills)

    def get_command_skills(self) -> list[SkillEntry]:
        """Get skills that are user-invocable as commands."""
        return [
            s for s in self._eligible.values()
            if s.invocation.user_invocable
        ]

    def status(self) -> dict[str, Any]:
        """Get skill registry status."""
        return {
            "total": len(self._skills),
            "eligible": len(self._eligible),
            "skills": [s.to_dict() for s in sorted(
                self._skills.values(), key=lambda s: s.name
            )],
        }


def get_skill_registry() -> SkillRegistry:
    """Get or create the global skill registry singleton."""
    global _registry
    if _registry is None:
        _registry = SkillRegistry()
    return _registry
