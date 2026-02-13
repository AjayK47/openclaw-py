"""
Skill Types: Data structures for skill definitions
=====================================================

Reference:
    reference-repo/src/agents/skills/types.ts → SkillEntry, OpenClawSkillMetadata
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SkillRequirements:
    """What a skill needs to be available.

    Reference: OpenClawSkillMetadata.requires in types.ts
    """
    bins: list[str] = field(default_factory=list)       # All must exist on PATH
    any_bins: list[str] = field(default_factory=list)    # At least one must exist
    env: list[str] = field(default_factory=list)         # Required env vars
    config: list[str] = field(default_factory=list)      # Required config paths


@dataclass
class SkillInstallSpec:
    """How to auto-install a skill's dependencies.

    Reference: SkillInstallSpec in types.ts
    """
    kind: str = ""       # "brew", "pip", "npm", "go", "download"
    id: str = ""
    label: str = ""
    package: str = ""    # Package name
    formula: str = ""    # Homebrew formula
    bins: list[str] = field(default_factory=list)
    os: list[str] = field(default_factory=list)


@dataclass
class SkillMetadata:
    """OpenClaw-specific skill metadata.

    Reference: OpenClawSkillMetadata in types.ts
    """
    emoji: str = ""
    always: bool = False                # Always include regardless of requirements
    homepage: str = ""
    os: list[str] = field(default_factory=list)  # Restrict to specific OS
    primary_env: str = ""               # Primary env var (e.g., GITHUB_TOKEN)
    requires: SkillRequirements = field(default_factory=SkillRequirements)
    install: list[SkillInstallSpec] = field(default_factory=list)


@dataclass
class SkillInvocation:
    """Controls who can trigger a skill.

    Reference: SkillInvocationPolicy in types.ts
    """
    user_invocable: bool = True           # Appears as a slash command
    disable_model_invocation: bool = False  # Exclude from model's system prompt


@dataclass
class SkillEntry:
    """A loaded skill ready for use.

    Reference: SkillEntry in types.ts
    """
    name: str                    # Skill identifier (matches directory name)
    description: str = ""        # Human-readable description
    body: str = ""               # Full Markdown body (after frontmatter)
    file_path: str = ""          # Path to SKILL.md
    base_dir: str = ""           # Skill directory
    source: str = ""             # Where loaded from: "bundled", "managed", "workspace"
    metadata: SkillMetadata = field(default_factory=SkillMetadata)
    invocation: SkillInvocation = field(default_factory=SkillInvocation)
    frontmatter: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize for API/WS responses."""
        return {
            "name": self.name,
            "description": self.description,
            "source": self.source,
            "filePath": self.file_path,
            "emoji": self.metadata.emoji,
            "always": self.metadata.always,
            "userInvocable": self.invocation.user_invocable,
        }
