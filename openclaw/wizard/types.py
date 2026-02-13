"""
Wizard: Type Definitions
=========================

Core types for the wizard system: steps, sessions, and results.

Reference:
    reference-repo/src/wizard/session.ts → WizardStep, WizardSessionStatus
    reference-repo/src/wizard/prompts.ts → WizardPrompter, WizardCancelledError
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal


# =============================================================================
# STEP TYPES
# =============================================================================

WizardStepType = Literal[
    "note",
    "select",
    "text",
    "confirm",
    "multiselect",
    "progress",
    "action",
]


@dataclass
class WizardStepOption:
    """An option in a select/multiselect step."""
    value: Any
    label: str
    hint: str | None = None


@dataclass
class WizardStep:
    """A single wizard step — the unit of interaction.

    The wizard flow produces a sequence of these steps. Each step
    is presented to the user (CLI or Web UI), and the user's answer
    is fed back to advance the flow.
    """
    id: str
    type: WizardStepType
    title: str | None = None
    message: str | None = None
    options: list[WizardStepOption] = field(default_factory=list)
    initial_value: Any = None
    placeholder: str | None = None
    sensitive: bool = False
    executor: Literal["gateway", "client"] | None = None


# =============================================================================
# SESSION STATUS
# =============================================================================

class WizardSessionStatus(str, Enum):
    """Status of a wizard session."""
    RUNNING = "running"
    DONE = "done"
    CANCELLED = "cancelled"
    ERROR = "error"


# =============================================================================
# RESULT TYPES
# =============================================================================

@dataclass
class WizardNextResult:
    """Result of calling next() on a wizard session."""
    done: bool
    step: WizardStep | None = None
    status: WizardSessionStatus = WizardSessionStatus.RUNNING
    error: str | None = None


# =============================================================================
# ERRORS
# =============================================================================

class WizardCancelledError(Exception):
    """Raised when a wizard is cancelled by the user."""
    def __init__(self, message: str = "wizard cancelled") -> None:
        super().__init__(message)
        self.name = "WizardCancelledError"
