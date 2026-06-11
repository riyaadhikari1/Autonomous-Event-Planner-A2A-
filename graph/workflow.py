"""
graph/workflow.py

LangGraph workflow definition for the event-planner.

"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from state.event_state import EventState
from graph.checkpoint import make_checkpointer, SafeSqliteSaver
from graph.nodes import (
    coordinator_node,
    venue_node,
    food_node,
    budget_node,
    schedule_node,
    finalize_node,
    escalate_node,
    awaiting_clarification_node,
)
from shared.config import config_manager
from shared.logging import get_logger

logger = get_logger(__name__)

_lg = config_manager.load("settings")["langgraph"]
MAX_ATTEMPTS: int  = _lg["max_attempts"]
MAX_NO_DISPATCH: int = _lg.get("max_no_dispatch", 3)
DB_PATH: str       = _lg["db_path"]

AGENT_KEYS = ("venue", "food", "schedule", "budget_check")
NODE_MAP = {
    "venue":        "venue_node",
    "food":         "food_node",
    "schedule":     "schedule_node",
    "budget_check": "budget_node",
}


# ---------------------------------------------------------------------------
# Routing helpers
# ---------------------------------------------------------------------------

def _all_clarifications_answered(state: EventState) -> bool:
    return all(r.answer is not None for r in state["clarification_requests"])


def should_dispatch(state: EventState):
    """
    Conditional edge from coordinator → next node(s).

    Priority order
    --------------
    1. All completed  → finalize
    2. Any agent hit max failures → escalate
    3. Unanswered clarifications → awaiting_clarification
    4. Dispatchable agents exist → Send() fan-out
    5. No-dispatch limit reached → escalate (prevent infinite loop)
    6. Fallback → coordinator (increment counter and re-evaluate)
    """
    # 1. Done
    if all(state[k].status == "completed" for k in AGENT_KEYS):
        return "finalize"

    # 2. Terminal failure
    if any(
        state[k].status == "failed" and state[k].attempts >= MAX_ATTEMPTS
        for k in AGENT_KEYS
    ):
        return "escalate"

    # 3. Waiting on human input
    if any(state[k].status == "needs_clarification" for k in AGENT_KEYS):
        if not _all_clarifications_answered(state):
            return "awaiting_clarification"

    # 4. Fan-out to ready agents
    dispatchable = [
        k for k in AGENT_KEYS
        if state[k].status in ("pending", "failed")
        and state[k].attempts < MAX_ATTEMPTS
    ]

    # schedule waits for venue — uses confirmed venue context (amenities, name)
    # to build a contextually appropriate activity timeline.
    if "schedule" in dispatchable:
        if state["venue"].status != "completed":
            logger.debug(
                "Holding schedule — waiting for venue (status=%s)",
                state["venue"].status,
            )
            dispatchable.remove("schedule")

    # budget_check depends on venue + food both being completed
    if "budget_check" in dispatchable:
        if not (
            state["venue"].status == "completed"
            and state["food"].status == "completed"
        ):
            logger.debug(
                "Holding budget_check — venue=%s food=%s",
                state["venue"].status, state["food"].status,
            )
            dispatchable.remove("budget_check")

    if dispatchable:
        return [Send(NODE_MAP[k], state) for k in dispatchable]

    # 5. Loop guard
    if state.get("no_dispatch_count", 0) >= MAX_NO_DISPATCH:
        logger.error("Coordinator fallback limit reached — escalating")
        return "escalate"

    # 6. Genuine fallback (e.g. budget_check still waiting for venue/food)
    logger.warning(
        "Coordinator fallback — nothing dispatchable yet "
        "(no_dispatch_count=%d)", state.get("no_dispatch_count", 0)
    )
    return "coordinator"


# ---------------------------------------------------------------------------
# Graph builder
# ---------------------------------------------------------------------------

def build_graph(db_path: str = DB_PATH) -> tuple[object, SafeSqliteSaver]:
    """Compile and return the LangGraph workflow and its checkpointer."""
    graph = StateGraph(EventState)

    # Nodes
    graph.add_node("coordinator",            coordinator_node)
    graph.add_node("venue_node",             venue_node)
    graph.add_node("food_node",              food_node)
    graph.add_node("budget_node",            budget_node)
    graph.add_node("schedule_node",          schedule_node)
    graph.add_node("finalize",               finalize_node)
    graph.add_node("escalate",               escalate_node)
    graph.add_node("awaiting_clarification", awaiting_clarification_node)

    # Edges
    graph.add_edge(START, "coordinator")
    graph.add_conditional_edges(
        "coordinator",
        should_dispatch,
        [
            "venue_node", "food_node", "budget_node", "schedule_node",
            "awaiting_clarification", "finalize", "escalate", "coordinator",
        ],
    )

    for node in ("venue_node", "food_node", "budget_node", "schedule_node"):
        graph.add_edge(node, "coordinator")

    graph.add_edge("awaiting_clarification", END)
    graph.add_edge("finalize", END)
    graph.add_edge("escalate", END)

    checkpointer = make_checkpointer(db_path)
    compiled = graph.compile(checkpointer=checkpointer)
    logger.info("Graph compiled successfully")
    return compiled, checkpointer