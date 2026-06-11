"""
graph/clarification.py

Helper that patches a clarification answer back into the graph state.

Called by POST /chat/clarify in app.py.  Returns a partial state dict
suitable for passing directly to graph.ainvoke().
"""

from __future__ import annotations

from datetime import datetime, timezone

from state.event_state import EventState
from state.models import AgentResult, ClarificationRequest
from shared.logging import get_logger

logger = get_logger(__name__)


def answer_clarification(
    state: EventState,
    clarification_id: str,
    answer: str,
) -> dict:
    """
    Find the unanswered clarification by id, mark it answered, and reset
    the associated agent to 'pending' so it will be retried.

    Parameters
    ----------
    state:
        Current checkpoint state retrieved from the graph.
    clarification_id:
        UUID of the ClarificationRequest to answer.
    answer:
        The human-supplied answer string.

    Returns
    -------
    dict
        Partial state patch: updated clarification list + agent reset.

    Raises
    ------
    ValueError
        If no unanswered clarification with the given id exists.
    """
    target = next(
        (
            r for r in state["clarification_requests"]
            if r.id == clarification_id and r.answer is None
        ),
        None,
    )

    if target is None:
        available = [
            r.id for r in state["clarification_requests"]
            if r.answer is None
        ]
        raise ValueError(
            f"Clarification '{clarification_id}' not found or already answered. "
            f"Unanswered IDs: {available}"
        )

    updated = target.model_copy(
        update={
            "answer": answer,
            "answered_at": datetime.now(timezone.utc),
        }
    )
    agent = target.agent

    logger.info(
        "Clarification answered — agent=%s id=%s", agent, clarification_id
    )

    return {
        "clarification_requests": [updated],
        agent: state[agent].model_copy(
            update={
                "status": "pending",
                "updated_at": datetime.now(timezone.utc),
            }
        ),
    }