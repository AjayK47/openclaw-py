"""
Wizard: Interactive Onboarding & Configuration
================================================

The Wizard system provides a step-by-step, interactive setup experience
for first-time users and configuration updates.

Two interfaces:
1. CLI (terminal) — Uses Rich/Typer prompts for a beautiful TUI
2. Gateway WebSocket — Serializes steps as JSON for Web UI consumption

Architecture:
    WizardStep       → A single step (select, text, confirm, note, etc.)
    WizardSession    → Stateful coroutine-based session engine
    WizardPrompter   → Abstract prompter interface
    run_onboarding   → The main onboarding flow

Reference:
    reference-repo/src/wizard/session.ts
    reference-repo/src/wizard/prompts.ts
    reference-repo/src/wizard/onboarding.ts
"""

from openclaw.wizard.types import (
    WizardStep,
    WizardStepType,
    WizardSessionStatus,
    WizardNextResult,
    WizardCancelledError,
)
from openclaw.wizard.session import WizardSession
from openclaw.wizard.onboarding import run_onboarding_wizard

__all__ = [
    "WizardStep",
    "WizardStepType",
    "WizardSessionStatus",
    "WizardNextResult",
    "WizardCancelledError",
    "WizardSession",
    "run_onboarding_wizard",
]
