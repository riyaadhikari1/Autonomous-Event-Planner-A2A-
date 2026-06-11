"""
graph/nodes.py

LangGraph node implementations.

Every agent node now:
1. Builds a typed Pydantic request model (from shared.schemas.agent_messages).
2. Serialises it to JSON via model_dump_json() — no hand-crafted strings.
3. Passes the JSON string to send_and_wait (transport layer).
4. The agent executor deserialises it with model_validate_json() — type-safe
   and schema-validated at both ends of the wire.
"""

from __future__ import annotations

from datetime import datetime, timezone

from state.event_state import EventState
from state.models import AgentResult, A2AMessage, ClarificationRequest
from transport.client import send_and_wait, ClarificationNeededRemote
from shared.schemas.agent_messages import (
    VenueRequest,
    FoodRequest,
    BudgetRequest,
    ScheduleRequest,
)
from shared.config import config_manager
from shared.logging import get_logger

logger = get_logger(__name__)

MAX_ATTEMPTS: int = config_manager.load("settings")["langgraph"]["max_attempts"]


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _summarize(msg: str) -> str:
    """Truncate long payloads for the A2A audit log."""
    return msg.replace("\n", " ")[:120]


def _get_event_type(state: EventState) -> str:
    """
    Resolve the event type from the most recent answered clarification.
    Falls back to 'unspecified' so the venue agent can raise INPUT_REQUIRED.
    """
    for req in reversed(state["clarification_requests"]):
        if req.agent == "venue" and req.answer:
            return req.answer
    return "unspecified"


def _approved_list(state: EventState) -> list[str]:
    return list(state["budget_approved_categories"])


# ---------------------------------------------------------------------------
# Core dispatcher
# ---------------------------------------------------------------------------

async def _run_agent(
    state: EventState,
    result_key: str,
    target: str,
    payload: str,              # JSON string from model_dump_json()
) -> dict:
    """
    Invoke a remote A2A agent and return the state patch.

    Guards
    ------
    * Already completed  → no-op (idempotent).
    * Max attempts reached → no-op (escalate_node will handle it).

    Returns
    -------
    dict
        Partial EventState to merge; empty dict means no update needed.
    """
    current: AgentResult = state[result_key]

    if current.status == "completed":
        return {}
    if current.attempts >= MAX_ATTEMPTS:
        return {}

    new_attempts = current.attempts + 1
    now = datetime.now(timezone.utc)

    log_entry = A2AMessage(
        source="coordinator",
        target=target,
        message_type=result_key,
        payload_summary=_summarize(payload),
    )

    try:
        result = await send_and_wait(target=target, payload=payload)

        updates: dict = {
            result_key: AgentResult(
                status="completed",
                data=result,
                attempts=new_attempts,
                started_at=now,
                updated_at=datetime.now(timezone.utc),
            ),
            "a2a_log": [
                log_entry.model_copy(
                    update={
                        "status": "completed",
                        "completed_at": datetime.now(timezone.utc),
                    }
                )
            ],
        }

        # Propagate budget state back into the graph for subsequent agents
        if "running_total" in result:
            updates["budget_running_total"] = result["running_total"]
        if "approved_category" in result:
            updates["budget_approved_categories"] = [result["approved_category"]]

        return updates

    except ClarificationNeededRemote as exc:
        return {
            result_key: current.model_copy(
                update={
                    "status": "needs_clarification",
                    "attempts": new_attempts,
                    "updated_at": now,
                }
            ),
            "clarification_requests": [
                ClarificationRequest(agent=exc.agent, question=exc.question)
            ],
            "a2a_log": [log_entry.model_copy(update={"status": "failed"})],
        }

    except Exception as exc:
        logger.error("Agent '%s' failed: %s", target, exc)
        return {
            result_key: current.model_copy(
                update={
                    "status": "failed",
                    "error": str(exc),
                    "attempts": new_attempts,
                    "updated_at": now,
                }
            ),
            "a2a_log": [log_entry.model_copy(update={"status": "failed"})],
        }


# ---------------------------------------------------------------------------
# Node functions
# ---------------------------------------------------------------------------

async def coordinator_node(state: EventState) -> dict:
    pending = [
        k for k in ("venue", "food", "schedule", "budget_check")
        if state[k].status != "completed"
    ]
    logger.info("Coordinator tick — pending: %s", pending)

    # Increment loop-guard counter so the graph can detect infinite loops
    return {"no_dispatch_count": state.get("no_dispatch_count", 0) + 1}


async def venue_node(state: EventState) -> dict:
    req = VenueRequest(
        attendees=state["attendees"],
        budget=state["budget"],
        event_type=_get_event_type(state),
        running_total=state["budget_running_total"],
        approved=_approved_list(state),
    )
    return await _run_agent(state, "venue", "venue", req.model_dump_json())


async def food_node(state: EventState) -> dict:
    req = FoodRequest(
        attendees=state["attendees"],
        budget=state["budget"],
        running_total=state["budget_running_total"],
        approved=_approved_list(state),
    )
    return await _run_agent(state, "food", "food", req.model_dump_json())


async def budget_node(state: EventState) -> dict:
    venue_cost = (state["venue"].data or {}).get("price", 0)
    food_cost  = (state["food"].data or {}).get("total_cost", 0)
    req = BudgetRequest(
        category="final_check",
        budget=state["budget"],
        total=venue_cost + food_cost,
        running_total=state["budget_running_total"],
        approved=_approved_list(state),
    )
    return await _run_agent(state, "budget_check", "budget", req.model_dump_json())


async def schedule_node(state: EventState) -> dict:
    venue_data = state["venue"].data or {}
    req = ScheduleRequest(
        attendees=state["attendees"],
        event_type=_get_event_type(state),
        venue_name=venue_data.get("name"),
        venue_amenities=venue_data.get("amenities", []),
    )
    return await _run_agent(state, "schedule", "schedule", req.model_dump_json())


async def awaiting_clarification_node(state: EventState) -> dict:
    unanswered = [
        {"id": r.id, "agent": r.agent, "question": r.question}
        for r in state["clarification_requests"]
        if r.answer is None
    ]
    logger.info("Awaiting %d clarification(s)", len(unanswered))
    return {
        "messages": [
            {
                "role": "system",
                "content": "awaiting_clarification",
                "pending": unanswered,
            }
        ]
    }


async def finalize_node(state: EventState) -> dict:
    logger.info("Finalizing plan")
    return {
        "final_plan": {
            "venue":          state["venue"].data,
            "food":           state["food"].data,
            "schedule":       state["schedule"].data,
            "budget_summary": state["budget_check"].data,
            "total_attendees": state["attendees"],
            "total_budget":   state["budget"],
        }
    }


async def escalate_node(state: EventState) -> dict:
    failed = [
        k for k in ("venue", "food", "schedule", "budget_check")
        if state[k].status == "failed"
    ]
    logger.error("Escalation triggered: %s", failed)
    return {
        "messages": [
            {
                "role": "system",
                "content": (
                    f"Terminal failure in agents: {failed}. "
                    "Needs human intervention."
                ),
            }
        ]
    }