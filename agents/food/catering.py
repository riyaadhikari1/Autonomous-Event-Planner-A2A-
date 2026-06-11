"""
agents/food/catering.py

Food / catering selection A2A agent.

Wire contract
-------------
IN  : JSON string deserialised into FoodRequest
OUT : JSON artifact matching FoodResponse schema
"""

from __future__ import annotations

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
    TaskState, TaskStatus, TaskStatusUpdateEvent,
)

import httpx

from shared.schemas.agent_messages import FoodRequest, BudgetRequest
from shared.schemas.data_loader import load_data
from shared.config import config_manager
from shared.logging import get_logger
from transport.client import send_and_wait

logger = get_logger(__name__)

food_card = AgentCard(
    name="food",
    description="Selects catering vendor and estimates total food cost.",
    version="1.0.0",
    capabilities=AgentCapabilities(streaming=True),
    supported_interfaces=[
        AgentInterface(protocol_binding="JSONRPC", url="http://localhost:8002")
    ],
    default_input_modes=["application/json"],
    default_output_modes=["application/json"],
)


class FoodExecutor(AgentExecutor):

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
            req = FoodRequest.model_validate_json(context.get_user_input())

            # ── Peer call: ask venue if it has kitchen facilities ──────────
            # This is a direct agent-to-agent call, not routed through the
            # coordinator.  The food agent uses the answer to decide whether
            # to prefer caterers that bring their own equipment.
            venue_has_kitchen = True   # default: assume kitchen available
            try:
                venue_url = config_manager.load("agents")["agents"]["venue"]["url"]
                async with httpx.AsyncClient(timeout=5.0) as client:
                    cap_resp = await client.get(
                        f"{venue_url}/capability",
                        params={"capability": "kitchen"},
                    )
                    if cap_resp.status_code == 200:
                        cap_data = cap_resp.json()
                        venue_has_kitchen = cap_data.get("available", True)
                        logger.info(
                            "FoodExecutor peer check — kitchen available: %s (%s)",
                            venue_has_kitchen,
                            cap_data.get("note", ""),
                        )
            except Exception as cap_exc:
                # Non-fatal: if the capability check fails, proceed normally.
                logger.warning(
                    "FoodExecutor: venue capability check failed (%s) — proceeding",
                    cap_exc,
                )

            # ── Caterer selection ──────────────────────────────────────────
            catering_budget = int(req.budget * 0.35)
            vendors = load_data("food")
            suitable = [
                v for v in vendors
                if v["min_attendees"] <= req.attendees <= v["max_attendees"]
                and (v["price_per_head"] * req.attendees) <= catering_budget
            ]
            if not suitable:
                raise ValueError(
                    f"No caterers for {req.attendees} attendees "
                    f"within NPR {catering_budget:,}"
                )

            # If venue has no kitchen, prefer caterers with self-contained
            # equipment (flagged via 'self_contained' field in food.json).
            # Fall back to full list if no self-contained caterers qualify.
            if not venue_has_kitchen:
                self_contained = [v for v in suitable if v.get("self_contained", False)]
                if self_contained:
                    suitable = self_contained
                    logger.info(
                        "FoodExecutor: no kitchen — filtered to %d self-contained caterers",
                        len(suitable),
                    )

            best = max(suitable, key=lambda v: v["rating"])
            total_cost = best["price_per_head"] * req.attendees
            logger.info(
                "FoodExecutor: selected '%s' total NPR %s (kitchen=%s)",
                best["vendor"], total_cost, venue_has_kitchen,
            )

            # ── Budget approval ────────────────────────────────────────────
            budget_req = BudgetRequest(
                category="food",
                budget=req.budget,
                amount=total_cost,
                running_total=req.running_total,
                approved=req.approved,
            )
            decision = await send_and_wait(
                target="budget",
                payload=budget_req.model_dump_json(),
            )
            if decision.get("status") == "rejected":
                raise ValueError(
                    f"Budget rejected food: {decision.get('reason')}"
                )

            # ── Build response payload ─────────────────────────────────────
            payload: dict = {
                "vendor":          best["vendor"],
                "menu_type":       best["menu_type"],
                "price_per_head":  best["price_per_head"],
                "total_cost":      total_cost,
                "rating":          best["rating"],
                "dietary_options": best["dietary_options"],
            }
            if "running_total" in decision:
                payload["running_total"] = decision["running_total"]
            if "approved_category" in decision:
                payload["approved_category"] = decision["approved_category"]

            await event_queue.enqueue_event(
                new_data_artifact_update_event(
                    task_id=context.task_id,
                    context_id=context.context_id,
                    name="food_result",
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
            logger.error("FoodExecutor failed: %s", exc)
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


async def health_handler(request: Request) -> JSONResponse:
    return JSONResponse({"status": "healthy", "agent": "food", "port": 8002})


def create_food_app() -> Starlette:
    handler = DefaultRequestHandlerV2(
        agent_executor=FoodExecutor(),
        task_store=InMemoryTaskStore(),
        agent_card=food_card,
    )
    routes = [Route("/health", endpoint=health_handler, methods=["GET"])]
    routes.extend(create_agent_card_routes(food_card))
    routes.extend(create_jsonrpc_routes(handler, "/"))
    return Starlette(routes=routes)