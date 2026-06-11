"""
state/event_state.py

LangGraph state definition for the event-planner workflow.

The annotated reducer functions (_append, _merge_clarifications) are kept
on the fields that require merge semantics rather than last-write-wins.
"""

from __future__ import annotations

from typing import Annotated, Optional, TypedDict
from uuid import uuid4

from state.models import AgentResult, A2AMessage, ClarificationRequest


# ---------------------------------------------------------------------------
# Reducer helpers
# ---------------------------------------------------------------------------

def _append(existing: list, new: list) -> list:
    """Append-only reducer — used for logs, messages, and history."""
    return existing + new


def _merge_clarifications(
    existing: list[ClarificationRequest],
    new: list[ClarificationRequest],
) -> list[ClarificationRequest]:
    """
    Upsert-by-id reducer.

    New items with the same id as existing ones overwrite them (e.g. when
    answer_clarification patches an answered clarification back into state).
    """
    merged = {c.id: c for c in existing}
    for item in new:
        merged[item.id] = item
    return list(merged.values())


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

class EventState(TypedDict):
    session_id: str
    user_request: str
    attendees: int
    budget: int
    budget_running_total: int
    final_plan: Optional[dict]

    # Per-agent results
    venue: AgentResult
    food: AgentResult
    schedule: AgentResult
    budget_check: AgentResult

    # Append-only fields
    budget_history: Annotated[list[dict], _append]
    budget_approved_categories: Annotated[list[str], _append]
    messages: Annotated[list[dict], _append]
    a2a_log: Annotated[list[A2AMessage], _append]

    # Upsert-by-id
    clarification_requests: Annotated[list[ClarificationRequest], _merge_clarifications]

    # Loop-guard counter
    no_dispatch_count: int


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def initial_state(user_request: str, attendees: int, budget: int) -> EventState:
    """
    Validate inputs and return a clean initial EventState.

    Raises
    ------
    ValueError
        If any input is out of range.
    """
    errors: list[str] = []
    if not user_request or not user_request.strip():
        errors.append("user_request cannot be empty")
    if not isinstance(attendees, int) or attendees <= 0 or attendees > 10_000:
        errors.append("attendees must be 1-10,000")
    if not isinstance(budget, int) or budget <= 0 or budget > 100_000_000:
        errors.append("budget must be 1-100,000,000")
    if errors:
        raise ValueError("Invalid initial state:\n" + "\n".join(errors))

    return {
        "session_id": str(uuid4()),
        "user_request": user_request.strip(),
        "attendees": attendees,
        "budget": budget,
        "budget_running_total": 0,
        "no_dispatch_count": 0,
        "budget_history": [
            {"amount": budget, "reason": "initial", "changed_at": None}
        ],
        "budget_approved_categories": [],
        "messages": [],
        "a2a_log": [],
        "clarification_requests": [],
        "venue":        AgentResult(),
        "food":         AgentResult(),
        "schedule":     AgentResult(),
        "budget_check": AgentResult(),
        "final_plan":   None,
    }