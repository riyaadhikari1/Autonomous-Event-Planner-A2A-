"""
agents/venue/search.py

Venue selection A2A agent.

Wire contract
-------------
IN  : JSON string deserialised into VenueRequest
OUT : JSON artifact matching VenueResponse schema

Clarification
-------------
If event_type is 'unspecified' the agent enters TASK_STATE_INPUT_REQUIRED
and asks the orchestrator what type of event is being planned.  The
coordinator's clarification flow will re-invoke the agent once answered.
"""

from __future__ import annotations

import uuid

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events.event_queue import EventQueue
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks.inmemory_task_store import InMemoryTaskStore
from a2a.helpers.proto_helpers import (
    new_task_from_user_message,
    new_data_artifact_update_event,
)
from a2a.types import (
    AgentCapabilities, AgentCard, AgentInterface,
    Message, Part, Role,
    TaskState, TaskStatus, TaskStatusUpdateEvent,
)

from shared.schemas.agent_messages import VenueRequest, BudgetRequest, VenueCapabilityRequest, VenueCapabilityResponse
from shared.schemas.data_loader import load_data
from shared.logging import get_logger
from transport.client import send_and_wait

logger = get_logger(__name__)

venue_card = AgentCard(
    name="venue",
    description="Finds suitable venues based on attendee count and budget.",
    version="1.0.0",
    capabilities=AgentCapabilities(streaming=True),
    supported_interfaces=[
        AgentInterface(protocol_binding="JSONRPC", url="http://localhost:8001")
    ],
    default_input_modes=["application/json"],
    default_output_modes=["application/json"],
)


class VenueExecutor(AgentExecutor):

    async def execute(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        await event_queue.enqueue_event(task)
        await event_queue.enqueue_event(
            TaskStatusUpdateEvent(
                task_id=context.task_id,
                context_id=context.context_id,
                status=TaskStatus(state=TaskState.TASK_STATE_WORKING),
            )
        )
        try:
            # ── Deserialise typed request ──────────────────────────────────
            req = VenueRequest.model_validate_json(context.get_user_input())

            # ── Clarification gate ─────────────────────────────────────────
            if not req.event_type or req.event_type == "unspecified":
                clarification_msg = Message()
                clarification_msg.message_id = str(uuid.uuid4())
                clarification_msg.role = Role.Value("ROLE_AGENT")
                part = Part()
                part.text = (
                    "What type of event is being planned? "
                    "(e.g. corporate teambuilding, conference, birthday party)"
                )
                clarification_msg.parts.append(part)
                await event_queue.enqueue_event(
                    TaskStatusUpdateEvent(
                        task_id=context.task_id,
                        context_id=context.context_id,
                        status=TaskStatus(
                            state=TaskState.TASK_STATE_INPUT_REQUIRED,
                            message=clarification_msg,
                        ),
                    )
                )
                return

            # ── Venue selection ────────────────────────────────────────────
            venues = load_data("venues")
            suitable = [
                v for v in venues
                if v["capacity"] >= req.attendees
                and v["price"] <= req.budget
                and req.event_type.lower() in [e.lower() for e in v["event_types"]]
            ]
            if not suitable:
                # Relax event_type filter before giving up
                suitable = [
                    v for v in venues
                    if v["capacity"] >= req.attendees and v["price"] <= req.budget
                ]
            if not suitable:
                raise ValueError(
                    f"No venues for {req.attendees} attendees "
                    f"under NPR {req.budget:,}"
                )

            best = min(suitable, key=lambda v: v["price"])
            logger.info(
                "VenueExecutor: selected '%s' @ NPR %s", best["name"], best["price"]
            )

            # ── Budget approval ────────────────────────────────────────────
            budget_req = BudgetRequest(
                category="venue",
                budget=req.budget,
                amount=best["price"],
                running_total=req.running_total,
                approved=req.approved,
            )
            decision = await send_and_wait(
                target="budget",
                payload=budget_req.model_dump_json(),
            )
            if decision.get("status") == "rejected":
                raise ValueError(
                    f"Budget rejected venue: {decision.get('reason')}"
                )

            # ── Build response payload ─────────────────────────────────────
            payload: dict = {
                "name":      best["name"],
                "price":     best["price"],
                "capacity":  best["capacity"],
                "address":   best["address"],
                "amenities": best["amenities"],
            }
            if "running_total" in decision:
                payload["running_total"] = decision["running_total"]
            if "approved_category" in decision:
                payload["approved_category"] = decision["approved_category"]

            # Register amenities for peer capability checks (food agent)
            _register_venue_amenities(best.get("amenities", []))

            await event_queue.enqueue_event(
                new_data_artifact_update_event(
                    task_id=context.task_id,
                    context_id=context.context_id,
                    name="venue_result",
                    data=payload,
                    media_type="application/json",
                    last_chunk=True,
                )
            )
            await event_queue.enqueue_event(
                TaskStatusUpdateEvent(
                    task_id=context.task_id,
                    context_id=context.context_id,
                    status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED),
                )
            )

        except Exception as exc:
            logger.error("VenueExecutor failed: %s", exc)
            await event_queue.enqueue_event(
                TaskStatusUpdateEvent(
                    task_id=context.task_id,
                    context_id=context.context_id,
                    status=TaskStatus(state=TaskState.TASK_STATE_FAILED),
                )
            )

    async def cancel(
        self, context: RequestContext, event_queue: EventQueue
    ) -> None:
        raise NotImplementedError("cancel not supported")


# ---------------------------------------------------------------------------
# Peer capability-check endpoint  (called by food agent, not by the graph)
# ---------------------------------------------------------------------------

# Map capability names to the amenity keywords we look for in venue data.
_CAPABILITY_KEYWORDS: dict[str, list[str]] = {
    "kitchen":  ["kitchen", "catering kitchen", "cooking"],
    "outdoor":  ["outdoor", "garden", "terrace", "courtyard"],
    "av":       ["av", "projector", "screen", "audio"],
    "parking":  ["parking", "car park"],
    "disabled": ["disabled", "accessible", "wheelchair"],
}

# In-process cache — populated once the venue executor completes.
# In a real system this would query a shared store (Redis, DB, etc.).
# Here we use a module-level dict so the food agent's peer call can
# read what VenueExecutor wrote in the same process.
_confirmed_venue_amenities: list[str] = []


def _register_venue_amenities(amenities: list[str]) -> None:
    """Called by VenueExecutor on success to make amenities available for peer calls."""
    global _confirmed_venue_amenities
    _confirmed_venue_amenities = [a.lower() for a in amenities]


async def capability_handler(request: Request) -> JSONResponse:
    """
    GET /capability?capability=kitchen

    Returns whether the confirmed venue supports the requested capability.
    Called peer-to-peer by the food agent before committing to a caterer.
    """
    try:
        cap_req = VenueCapabilityRequest(capability=request.query_params.get("capability", ""))
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    keywords = _CAPABILITY_KEYWORDS.get(cap_req.capability.lower(), [cap_req.capability.lower()])
    available = any(
        any(kw in amenity for kw in keywords)
        for amenity in _confirmed_venue_amenities
    )
    note = None
    if cap_req.capability.lower() == "kitchen" and available:
        note = "Kitchen available — caterers may use venue facilities"
    elif cap_req.capability.lower() == "kitchen" and not available:
        note = "No kitchen — caterers must bring own equipment"

    resp = VenueCapabilityResponse(
        capability=cap_req.capability,
        available=available,
        note=note,
    )
    logger.info("CapabilityCheck: %s available=%s", cap_req.capability, available)
    return JSONResponse(resp.model_dump())


async def health_handler(request: Request) -> JSONResponse:
    return JSONResponse({"status": "healthy", "agent": "venue", "port": 8001})


def create_venue_app() -> Starlette:
    handler = DefaultRequestHandlerV2(
        agent_executor=VenueExecutor(),
        task_store=InMemoryTaskStore(),
        agent_card=venue_card,
    )
    routes = [
        Route("/health",      endpoint=health_handler,     methods=["GET"]),
        Route("/capability",  endpoint=capability_handler, methods=["GET"]),
    ]
    routes.extend(create_agent_card_routes(venue_card))
    routes.extend(create_jsonrpc_routes(handler, "/"))
    return Starlette(routes=routes)