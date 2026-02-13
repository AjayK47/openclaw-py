"""
System Prompt Builder: Constructs the agent's system prompt from workspace files
==================================================================================

The system prompt defines who the AI is, what it can do, and how it should behave.
It's assembled from multiple sections, each optionally enriched by workspace files.

Reference:
    reference-repo/src/agents/system-prompt.ts → buildAgentSystemPrompt()

Prompt structure:
    1. Identity section (name, personality from SOUL.md)
    2. Agent instructions (from AGENTS.md)
    3. Tools section (available tools, from TOOLS.md)
    4. Workspace section (working directory context)
    5. Runtime section (OS, model, shell info)
    6. Time section (current date/time)
    7. User section (from USER.md)
    8. Memory section (from MEMORY.md)
"""

from __future__ import annotations

import os
import platform
import time
from datetime import datetime, timezone
from typing import Any

from openclaw.agent.workspace import (
    WorkspaceBootstrapFile,
    load_bootstrap_files,
)
from openclaw.infra import get_logger

log = get_logger("agent/prompt")


# =============================================================================
# PROMPT SECTIONS — each builds one part of the system prompt
# =============================================================================

def build_identity_section(soul_content: str | None = None) -> str:
    """Build the identity/personality section.

    Reference: top of buildAgentSystemPrompt() — identity line + SOUL.md
    """
    identity = "You are a personal assistant running inside OpenClaw."
    if soul_content:
        identity += (
            "\n\nIf SOUL.md is present, embody its persona and tone. "
            "Avoid stiff, generic replies; follow its guidance unless "
            "higher-priority instructions override it."
            f"\n\n{soul_content}"
        )
    return identity


def build_instructions_section(agents_content: str | None = None) -> str:
    """Build the instructions section from AGENTS.md.

    Reference: agents file loading in buildAgentSystemPrompt()
    """
    if not agents_content:
        return ""
    return f"<instructions>\n{agents_content}\n</instructions>"


_CORE_TOOL_SUMMARIES: dict[str, str] = {
    "read": "Read file contents",
    "write": "Create or overwrite files",
    "edit": "Make precise edits to files",
    "exec": "Run shell commands",
    "process": "Manage background processes (list/poll/kill)",
    "message": "Send messages to channels (Telegram, WhatsApp, webchat, etc.)",
    "gateway": "Read/modify OpenClaw config and restart the gateway",
    "web_search": "Search the web",
    "web_fetch": "Fetch content from a URL",
    "image_generation": "Generate images from text descriptions",
    "canvas": "Present live UI artifacts",
    "cron": "Manage scheduled tasks (reminders, recurring jobs)",
    "session": "Manage agent sessions",
    "channel_action": "Channel-specific actions (polls, reactions, etc.)",
    "whatsapp_login": "Start WhatsApp bridge, generate QR code for linking, check connection status",
}


def build_tools_section(
    tools_content: str | None = None,
    tool_names: list[str] | None = None,
) -> str:
    """Build the tools section.

    Reference: Tooling + Tool Call Style + Safety sections in system-prompt.ts
    """
    parts: list[str] = []

    # Tool listing with summaries (like the reference repo)
    if tool_names:
        tool_lines: list[str] = []
        for name in tool_names:
            summary = _CORE_TOOL_SUMMARIES.get(name)
            tool_lines.append(f"- {name}: {summary}" if summary else f"- {name}")
        parts.append("## Tooling\nTool availability (filtered by policy):\n"
                      "Tool names are case-sensitive. Call tools exactly as listed.\n"
                      + "\n".join(tool_lines))

    if tools_content:
        parts.append(tools_content)

    # Tool Call Style — from reference repo
    parts.append(
        "## Tool Call Style\n"
        "Default: do not narrate routine, low-risk tool calls (just call the tool).\n"
        "Narrate only when it helps: multi-step work, complex/challenging problems, "
        "sensitive actions (e.g., deletions), or when the user explicitly asks.\n"
        "Keep narration brief and value-dense; avoid repeating obvious steps.\n"
        "Use plain human language for narration unless in a technical context."
    )

    # Safety — from reference repo
    parts.append(
        "## Safety\n"
        "You have no independent goals: do not pursue self-preservation, replication, "
        "resource acquisition, or power-seeking; avoid long-term plans beyond the user's request.\n"
        "Prioritize safety and human oversight over completion; if instructions conflict, "
        "pause and ask; comply with stop/pause/audit requests and never bypass safeguards.\n"
        "Do not manipulate or persuade anyone to expand access or disable safeguards."
    )

    # Gateway guidance (if gateway tool is available)
    if tool_names and "gateway" in tool_names:
        parts.append(
            "## Gateway / Config\n"
            "Use the `gateway` tool to read and modify OpenClaw configuration.\n"
            "- config.get: Read current config + hash (always do this first)\n"
            "- config.schema: Get the config JSON Schema (to see valid fields)\n"
            "- config.patch: Safe partial update — merges with existing config\n"
            "- config.apply: Full config replacement (use sparingly)\n"
            "- restart: Restart the gateway\n\n"
            "When the user asks to set up a channel (Telegram, Signal, Discord, etc.):\n"
            "1. Use `gateway` with action=config.get to read the current config and get the baseHash\n"
            "2. Ask the user for any required credentials (e.g., Telegram bot token)\n"
            "3. Use `gateway` with action=config.patch to add the channel config\n\n"
            "For WhatsApp setup specifically, use the `whatsapp_login` tool:\n"
            "1. Call whatsapp_login(action='start') — auto-installs deps, starts bridge, returns QR code\n"
            "2. IMPORTANT: Show the QR code to the user and STOP. Do NOT immediately call 'wait'.\n"
            "   Let the user tell you when they've scanned it.\n"
            "3. Only after the user confirms they scanned, call whatsapp_login(action='wait')\n"
            "4. Once connected, use gateway(action='config.patch') to enable WhatsApp in config\n\n"
            "Do NOT run config.apply or config.patch unless the user explicitly requests "
            "a config change; if it's not explicit, ask first."
        )

    # Messaging guidance
    if tool_names and "message" in tool_names:
        parts.append(
            "## Messaging\n"
            "- Reply in current session automatically routes to the source channel\n"
            "- Never use exec/curl for provider messaging; OpenClaw handles all routing internally\n"
            "- Use `message` for proactive sends and channel actions (polls, reactions, etc.)"
        )

    if not parts:
        return ""

    return "<tools>\n" + "\n\n".join(parts) + "\n</tools>"


def build_workspace_section(workspace_dir: str | None = None) -> str:
    """Build the workspace context section.

    Reference: workspace path section in buildAgentSystemPrompt()
    Includes a file listing so the agent knows what files already exist.
    """
    if not workspace_dir:
        return ""

    lines = [
        "## Workspace",
        f"Your working directory is: {workspace_dir}",
        "Treat this directory as the single global workspace for file operations "
        "unless explicitly instructed otherwise.",
    ]

    # List workspace files so the agent knows what exists
    try:
        entries = sorted(os.listdir(workspace_dir))
        if entries:
            lines.append("")
            lines.append("Files in workspace:")
            for entry in entries:
                full = os.path.join(workspace_dir, entry)
                if os.path.isdir(full):
                    lines.append(f"  {entry}/")
                else:
                    lines.append(f"  {entry}")
    except OSError:
        pass

    lines.append("")
    lines.append(
        "## Workspace Files (injected)\n"
        "These user-editable files are loaded by OpenClaw and included in Project Context.\n"
        "Use the `read` tool to view existing files. "
        "Use `edit` to make precise changes to existing files. "
        "Only use `write` to create NEW files or overwrite when explicitly asked."
    )

    return "<workspace>\n" + "\n".join(lines) + "\n</workspace>"


def build_runtime_section(
    model: str | None = None,
    provider: str | None = None,
) -> str:
    """Build the runtime information section.

    Reference: buildRuntimeLine() in system-prompt.ts
    """
    os_name = platform.system().lower()
    arch = platform.machine()
    shell = os.environ.get("SHELL", "/bin/bash")
    python_version = platform.python_version()

    parts = [
        f"OS: {os_name} ({arch})",
        f"Shell: {shell}",
        f"Python: {python_version}",
    ]

    if model and provider:
        parts.append(f"Model: {provider}/{model}")
    elif model:
        parts.append(f"Model: {model}")

    return "<runtime>\n" + "\n".join(parts) + "\n</runtime>"


def build_time_section() -> str:
    """Build the current time section.

    Reference: buildTimeSection() in system-prompt.ts
    """
    now = datetime.now(timezone.utc)
    local_now = datetime.now()

    utc_str = now.strftime("%Y-%m-%d %H:%M:%S UTC")
    local_str = local_now.strftime("%Y-%m-%d %H:%M:%S %Z")

    return f"<time>\nCurrent time: {local_str} ({utc_str})\n</time>"


def build_user_section(user_content: str | None = None) -> str:
    """Build the user info section from USER.md.

    Reference: buildUserIdentitySection() in system-prompt.ts
    """
    if not user_content:
        return ""
    return f"<user_info>\n{user_content}\n</user_info>"


def build_memory_section(
    memory_content: str | None = None,
    *,
    has_memory_tools: bool = False,
) -> str:
    """Build the memory section from MEMORY.md.

    Reference: buildMemorySection() in system-prompt.ts
    """
    parts = []
    if has_memory_tools:
        parts.append(
            "## Memory Recall\n"
            "Before answering anything about prior work, decisions, dates, people, "
            "preferences, or todos:\n"
            "run `memory_search` on MEMORY.md + memory/*.md; then use `memory_get` "
            "to pull only the needed lines.\n"
            "If low confidence after search, say you checked.\n"
            "Citations: include Source: <path#line> when it helps the user verify."
        )
    if memory_content:
        parts.append(f"<memory>\n{memory_content}\n</memory>")
    return "\n\n".join(parts) if parts else ""


def build_skills_section(skills_prompt: str | None = None) -> str:
    """Build the skills section for the system prompt.

    Reference: buildSkillsSection() in system-prompt.ts
    """
    if not skills_prompt:
        return ""
    return skills_prompt


# =============================================================================
# MAIN PROMPT BUILDER
# =============================================================================

def build_system_prompt(
    *,
    workspace_dir: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    tool_names: list[str] | None = None,
    extra_system_prompt: str | None = None,
    bootstrap_files: list[WorkspaceBootstrapFile] | None = None,
    skills_prompt: str | None = None,
    has_memory_tools: bool = False,
) -> str:
    """Build the complete agent system prompt.

    Reference: buildAgentSystemPrompt() in system-prompt.ts

    Assembles all sections in order, skipping empty sections.
    """
    # Load bootstrap files if not provided
    if bootstrap_files is None:
        bootstrap_files = load_bootstrap_files(workspace_dir)

    # Extract content from bootstrap files
    content_map: dict[str, str] = {}
    for f in bootstrap_files:
        if not f.missing and f.content:
            content_map[f.name] = f.content

    # Build sections
    sections: list[str] = []

    # 1. Identity (always present)
    sections.append(build_identity_section(content_map.get("SOUL.md")))

    # 2. Instructions (AGENTS.md)
    instructions = build_instructions_section(content_map.get("AGENTS.md"))
    if instructions:
        sections.append(instructions)

    # 3. Tools
    tools = build_tools_section(content_map.get("TOOLS.md"), tool_names)
    if tools:
        sections.append(tools)

    # 4. Workspace
    workspace = build_workspace_section(workspace_dir)
    if workspace:
        sections.append(workspace)

    # 5. Runtime
    sections.append(build_runtime_section(model, provider))

    # 6. Time
    sections.append(build_time_section())

    # 7. User
    user = build_user_section(content_map.get("USER.md"))
    if user:
        sections.append(user)

    # 8. Skills (Phase 6)
    skills = build_skills_section(skills_prompt)
    if skills:
        sections.append(skills)

    # 9. Memory
    memory = build_memory_section(
        content_map.get("MEMORY.md") or content_map.get("memory.md"),
        has_memory_tools=has_memory_tools,
    )
    if memory:
        sections.append(memory)

    # 10. Extra system prompt (from config or API)
    if extra_system_prompt:
        sections.append(extra_system_prompt)

    prompt = "\n\n".join(sections)

    log.debug(
        "system_prompt_built",
        sections=len(sections),
        characters=len(prompt),
        has_soul="SOUL.md" in content_map,
        has_agents="AGENTS.md" in content_map,
        has_tools="TOOLS.md" in content_map,
        has_memory="MEMORY.md" in content_map or "memory.md" in content_map,
    )

    return prompt
