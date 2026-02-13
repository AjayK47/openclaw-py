"""
Skill Frontmatter Parser: Extract YAML frontmatter from SKILL.md
==================================================================

Each SKILL.md has this structure:

    ---
    name: github
    description: "Interact with GitHub..."
    metadata: { "openclaw": { "emoji": "🐙", "requires": { "bins": ["gh"] } } }
    ---

    # GitHub Skill
    (markdown instructions the model reads)

The frontmatter is YAML, but the `metadata` value is a JSON5 string
that gets parsed separately.

Reference:
    reference-repo/src/agents/skills/frontmatter.ts
"""

from __future__ import annotations

import json
import re
from typing import Any

from openclaw.skills.types import (
    SkillEntry,
    SkillMetadata,
    SkillRequirements,
    SkillInstallSpec,
    SkillInvocation,
)
from openclaw.infra import get_logger

log = get_logger("skills.frontmatter")

# Frontmatter delimiter
_FM_PATTERN = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


def parse_skill_file(file_path: str, *, source: str = "unknown") -> SkillEntry | None:
    """Parse a SKILL.md file into a SkillEntry.

    Reference: parseFrontmatter() + resolveOpenClawMetadata() in frontmatter.ts

    Args:
        file_path: Path to the SKILL.md file
        source: Where the skill came from ("bundled", "managed", "workspace")

    Returns:
        SkillEntry if valid, None if parsing fails
    """
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
    except (OSError, IOError) as e:
        log.error("skill_read_error", path=file_path, error=str(e))
        return None

    return parse_skill_content(content, file_path=file_path, source=source)


def parse_skill_content(
    content: str,
    *,
    file_path: str = "",
    source: str = "unknown",
) -> SkillEntry | None:
    """Parse SKILL.md content into a SkillEntry.

    Separated from parse_skill_file for testing.
    """
    frontmatter, body = _split_frontmatter(content)

    if frontmatter is None:
        log.warning("skill_no_frontmatter", path=file_path)
        return None

    # Parse YAML frontmatter (simple key: value parsing)
    fm = _parse_yaml_frontmatter(frontmatter)

    name = fm.get("name", "")
    if not name:
        log.warning("skill_no_name", path=file_path)
        return None

    description = fm.get("description", "")

    # Parse metadata (JSON5/JSON string)
    metadata = _resolve_metadata(fm.get("metadata", ""))
    invocation = _resolve_invocation(fm)

    import os
    base_dir = os.path.dirname(file_path) if file_path else ""

    return SkillEntry(
        name=name,
        description=description,
        body=body.strip(),
        file_path=file_path,
        base_dir=base_dir,
        source=source,
        metadata=metadata,
        invocation=invocation,
        frontmatter=fm,
    )


def _split_frontmatter(content: str) -> tuple[str | None, str]:
    """Split content into frontmatter and body."""
    match = _FM_PATTERN.match(content)
    if match:
        frontmatter = match.group(1)
        body = content[match.end():]
        return frontmatter, body
    return None, content


def _parse_yaml_frontmatter(text: str) -> dict[str, str]:
    """Parse simple YAML frontmatter into key-value pairs.

    This is a simplified YAML parser that handles the common cases
    in SKILL.md files without requiring a full YAML library.

    Reference: parseFrontmatterBlock() utility
    """
    result: dict[str, str] = {}
    current_key = ""
    current_value_lines: list[str] = []

    for line in text.split("\n"):
        # Check if this is a new key: value pair
        if re.match(r"^[a-zA-Z_-]+\s*:", line) and not line.strip().startswith("#"):
            # Save previous key if any
            if current_key:
                result[current_key] = "\n".join(current_value_lines).strip()

            # Parse new key
            colon_idx = line.index(":")
            current_key = line[:colon_idx].strip()
            value = line[colon_idx + 1:].strip()

            # Handle quoted strings
            if value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            elif value.startswith("'") and value.endswith("'"):
                value = value[1:-1]

            current_value_lines = [value]
        else:
            # Continuation of multiline value
            current_value_lines.append(line)

    # Save last key
    if current_key:
        result[current_key] = "\n".join(current_value_lines).strip()

    return result


def _resolve_metadata(raw: str) -> SkillMetadata:
    """Parse the metadata field (JSON5/JSON string) into SkillMetadata.

    Reference: resolveOpenClawMetadata() in frontmatter.ts

    The metadata field is a JSON string like:
      { "openclaw": { "emoji": "🐙", "requires": { "bins": ["gh"] } } }
    """
    if not raw or not raw.strip():
        return SkillMetadata()

    try:
        # Try JSON5 first (if available), then plain JSON
        try:
            import json5
            parsed = json5.loads(raw)
        except ImportError:
            parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        log.debug("skill_metadata_parse_error", raw=raw[:100])
        return SkillMetadata()

    if not isinstance(parsed, dict):
        return SkillMetadata()

    # Look for "openclaw" key
    oc = parsed.get("openclaw", parsed)  # Fallback to top-level if no openclaw key
    if not isinstance(oc, dict):
        return SkillMetadata()

    # Parse requirements
    req_data = oc.get("requires", {})
    requires = SkillRequirements(
        bins=req_data.get("bins", []),
        any_bins=req_data.get("anyBins", []),
        env=req_data.get("env", []),
        config=req_data.get("config", []),
    )

    # Parse install specs
    install_data = oc.get("install", [])
    installs = []
    for spec in install_data:
        if isinstance(spec, dict):
            installs.append(SkillInstallSpec(
                kind=spec.get("kind", ""),
                id=spec.get("id", ""),
                label=spec.get("label", ""),
                package=spec.get("package", ""),
                formula=spec.get("formula", ""),
                bins=spec.get("bins", []),
                os=spec.get("os", []),
            ))

    return SkillMetadata(
        emoji=oc.get("emoji", ""),
        always=oc.get("always", False),
        homepage=oc.get("homepage", ""),
        os=oc.get("os", []),
        primary_env=oc.get("primaryEnv", ""),
        requires=requires,
        install=installs,
    )


def _resolve_invocation(fm: dict[str, str]) -> SkillInvocation:
    """Parse invocation policy from frontmatter.

    Reference: resolveSkillInvocationPolicy() in frontmatter.ts
    """
    user_invocable = fm.get("user-invocable", "true").lower() != "false"
    disable_model = fm.get("disable-model-invocation", "false").lower() == "true"

    return SkillInvocation(
        user_invocable=user_invocable,
        disable_model_invocation=disable_model,
    )
