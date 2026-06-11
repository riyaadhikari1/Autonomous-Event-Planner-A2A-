"""
agents/budget/check.py

Budget approval A2A agent.

Wire contract
-------------
IN  : JSON string deserialised into BudgetRequest
OUT : JSON artifact matching BudgetResponse schema

Modes
-----
* category == "final_check"  → compare req.total against req.budget
* any other category         → incremental cost check with idempotency guard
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

from shared.schemas.agent_messages import BudgetRequest
from shared.logging import get_logger

logger = get_logger(__name__)

budget_card = AgentCard(
    name="budget",
    description="Approves or rejects cost proposals against running total.",
    version="1.0.0",
    capabilities=AgentCapabilities(streaming=True),
    supported_interfaces=[
        AgentInterface(protocol_binding="JSONRPC", url="http://localhost:8003")
    ],
    default_input_modes=["application/json"],
    default_output_modes=["application/json"],
)


class BudgetExecutor(AgentExecutor):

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
            req = BudgetRequest.model_validate_json(context.get_user_input())

            logger.info(
                "BudgetExecutor: category=%s amount=%s running_total=%s budget=%s",
                req.category, req.amount, req.running_total, req.budget,
            )

            approved_set = set(req.approved)

            # ── Decision logic ─────────────────────────────────────────────
            if req.category == "final_check":
                if req.total <= req.budget:
                    payload = {
                        "status": "approved",
                        "reason": "grand total within budget",
                        "running_total": req.total,
                        "remaining": req.budget - req.total,
                    }
                else:
                    shortfall = req.total - req.budget
                    payload = {
                        "status": "rejected",
                        "reason": f"Grand total exceeds budget by NPR {shortfall:,}",
                        "running_total": req.total,
                        "remaining": req.budget - req.total,
                    }

            elif req.category in approved_set:
                logger.warning(
                    "Category '%s' already approved — idempotent", req.category
                )
                payload = {
                    "status": "approved",
                    "reason": "already approved (idempotent)",
                    "running_total": req.running_total,
                    "remaining": req.budget - req.running_total,
                }

            elif req.running_total + req.amount <= req.budget:
                new_total = req.running_total + req.amount
                payload = {
                    "status": "approved",
                    "reason": "within budget",
                    "running_total": new_total,
                    "remaining": req.budget - new_total,
                    "approved_category": req.category,
                }

            else:
                shortfall = (req.running_total + req.amount) - req.budget
                payload = {
                    "status": "rejected",
                    "reason": f"Exceeds budget by NPR {shortfall:,}",
                    "running_total": req.running_total,
                    "remaining": req.budget - req.running_total,
                }

            # ── Emit result ────────────────────────────────────────────────
            await event_queue.enqueue_event(
                new_data_artifact_update_event(
                    task_id=context.task_id,
                    context_id=context.context_id,
                    name="budget_result",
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
            logger.error("BudgetExecutor failed: %s", exc)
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
    return JSONResponse({"status": "healthy", "agent": "budget", "port": 8003})


def create_budget_app() -> Starlette:
    handler = DefaultRequestHandlerV2(
        agent_executor=BudgetExecutor(),
        task_store=InMemoryTaskStore(),
        agent_card=budget_card,
    )
    routes = [Route("/health", endpoint=health_handler, methods=["GET"])]
    routes.extend(create_agent_card_routes(budget_card))
    routes.extend(create_jsonrpc_routes(handler, "/"))
    return Starlette(routes=routes)