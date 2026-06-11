"""
agents/schedule/timeline.py

Schedule / timeline generation A2A agent.

Wire contract
-------------
IN  : JSON string deserialised into ScheduleRequest
OUT : JSON artifact matching ScheduleResponse schema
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

from shared.schemas.agent_messages import ScheduleRequest
from shared.schemas.data_loader import load_data
from shared.logging import get_logger

logger = get_logger(__name__)

_EVENT_TYPE_MAP: dict[str, str] = {
    "teambuilding": "teambuilding",
    "corporate":    "teambuilding",
    "conference":   "conference",
    "social":       "social",
    "birthday":     "social",
    "wedding":      "social",
}

schedule_card = AgentCard(
    name="schedule",
    description="Generates a timeline of activities for the event.",
    version="1.0.0",
    capabilities=AgentCapabilities(streaming=True),
    supported_interfaces=[
        AgentInterface(protocol_binding="JSONRPC", url="http://localhost:8004")
    ],
    default_input_modes=["application/json"],
    default_output_modes=["application/json"],
)


class ScheduleExecutor(AgentExecutor):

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
            req = ScheduleRequest.model_validate_json(context.get_user_input())

            # ── Activity lookup ────────────────────────────────────────────
            schedules = load_data("schedules")
            schedule_key = _EVENT_TYPE_MAP.get(
                req.event_type.lower(), "teambuilding"
            )
            activities = schedules[schedule_key]

            # If the venue has outdoor amenities, flag outdoor-friendly activities.
            # This is where venue context meaningfully changes the schedule output.
            outdoor_venue = any(
                "outdoor" in a.lower() or "garden" in a.lower() or "terrace" in a.lower()
                for a in req.venue_amenities
            )
            if outdoor_venue:
                activities = [
                    {**act, "venue_note": "outdoor venue available"}
                    if act.get("setting") == "outdoor" or "outdoor" in act.get("activity", "").lower()
                    else act
                    for act in activities
                ]

            start_h = (
                int(activities[0]["time"].split(":")[0]) if activities else 8
            )
            last = activities[-1]
            end_h, end_m = map(int, last["time"].split(":"))
            end_total = end_h * 60 + end_m + last["duration_minutes"]
            duration_hours = round((end_total - start_h * 60) / 60)

            logger.info(
                "ScheduleExecutor: event_type=%s key=%s activities=%d venue=%s outdoor=%s",
                req.event_type, schedule_key, len(activities),
                req.venue_name or "unknown", outdoor_venue,
            )

            await event_queue.enqueue_event(
                new_data_artifact_update_event(
                    task_id=context.task_id,
                    context_id=context.context_id,
                    name="schedule_result",
                    data={
                        "event_date":           "TBD",
                        "total_duration_hours": duration_hours,
                        "activities":           activities,
                        "venue_name":           req.venue_name,
                        "outdoor_venue":        outdoor_venue,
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
            logger.error("ScheduleExecutor failed: %s", exc)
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
    return JSONResponse({"status": "healthy", "agent": "schedule", "port": 8004})


def create_schedule_app() -> Starlette:
    handler = DefaultRequestHandlerV2(
        agent_executor=ScheduleExecutor(),
        task_store=InMemoryTaskStore(),
        agent_card=schedule_card,
    )
    routes = [Route("/health", endpoint=health_handler, methods=["GET"])]
    routes.extend(create_agent_card_routes(schedule_card))
    routes.extend(create_jsonrpc_routes(handler, "/"))
    return Starlette(routes=routes)