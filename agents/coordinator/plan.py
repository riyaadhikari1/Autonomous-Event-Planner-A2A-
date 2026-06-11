"""
agents/coordinator/plan.py

Coordinator A2A agent stub.

This agent exists as an A2A-discoverable endpoint, but the real
orchestration logic lives in the LangGraph workflow (graph/workflow.py).
This executor simply acknowledges the request and lets the graph drive.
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

from shared.logging import get_logger

logger = get_logger(__name__)

coordinator_card = AgentCard(
    name="coordinator",
    description="Orchestrates all sub-agents to produce a final event plan.",
    version="1.0.0",
    capabilities=AgentCapabilities(streaming=True),
    supported_interfaces=[
        AgentInterface(protocol_binding="JSONRPC", url="http://localhost:8000")
    ],
    default_input_modes=["application/json"],
    default_output_modes=["application/json"],
)


class CoordinatorExecutor(AgentExecutor):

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
            logger.info(
                "CoordinatorExecutor received: %.120s",
                context.get_user_input(),
            )
            await event_queue.enqueue_event(
                new_data_artifact_update_event(
                    task_id=context.task_id,
                    context_id=context.context_id,
                    name="coordinator_result",
                    data={
                        "status":  "received",
                        "message": "LangGraph workflow is in control.",
                    },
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
            logger.error("CoordinatorExecutor failed: %s", exc)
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
    return JSONResponse(
        {"status": "healthy", "agent": "coordinator", "port": 8000}
    )


def create_coordinator_app() -> Starlette:
    handler = DefaultRequestHandlerV2(
        agent_executor=CoordinatorExecutor(),
        task_store=InMemoryTaskStore(),
        agent_card=coordinator_card,
    )
    routes = [Route("/health", endpoint=health_handler, methods=["GET"])]
    routes.extend(create_agent_card_routes(coordinator_card))
    routes.extend(create_jsonrpc_routes(handler, "/"))
    return Starlette(routes=routes)