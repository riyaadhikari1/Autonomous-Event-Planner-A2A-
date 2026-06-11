"""
app.py

FastAPI application — HTTP API layer for the event-planner system.

Endpoints
---------
GET  /                     → HTML UI
POST /chat                 → Run full planning workflow (blocking)
GET  /chat/stream          → SSE stream of graph node outputs
POST /chat/clarify         → Answer a pending clarification
GET  /chat/status/{tid}    → Poll current state of a session
GET  /health               → Liveness probe
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from graph.clarification import answer_clarification
from graph.workflow import build_graph
from state.event_state import initial_state
from shared.config import config_manager
from shared.logging import get_logger

logger = get_logger(__name__)

app = FastAPI(title="Event Planner", version="1.0.0")

_graph = None
_checkpointer = None


def get_graph():
    global _graph, _checkpointer
    if _graph is None:
        _graph, _checkpointer = build_graph()
    return _graph


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------

class PlanRequest(BaseModel):
    user_request: str
    attendees: int
    budget: int
    thread_id: str = "default"


class ClarifyRequest(BaseModel):
    thread_id: str
    clarification_id: str
    answer: str


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/ui", response_class=HTMLResponse)
async def ui():
    return HTMLResponse(Path("ui.html").read_text(encoding="utf-8"))


@app.post("/chat")
async def chat(req: PlanRequest):
    graph = get_graph()
    state = initial_state(
        user_request=req.user_request,
        attendees=req.attendees,
        budget=req.budget,
    )
    config = {"configurable": {"thread_id": req.thread_id}}
    logger.info("POST /chat thread_id=%s", req.thread_id)
    result = await graph.ainvoke(state, config=config)
    return {
        "thread_id": req.thread_id,
        "final_plan": result.get("final_plan"),
        "messages":   result.get("messages", []),
        "clarification_requests": [
            {"id": r.id, "agent": r.agent, "question": r.question}
            for r in result.get("clarification_requests", [])
            if r.answer is None
        ],
    }


@app.get("/chat/stream")
async def chat_stream(
    user_request: str,
    attendees: int,
    budget: int,
    thread_id: str = "stream-001",
):
    graph = get_graph()
    state = initial_state(
        user_request=user_request,
        attendees=attendees,
        budget=budget,
    )
    config = {"configurable": {"thread_id": thread_id}}
    logger.info("GET /chat/stream thread_id=%s", thread_id)

    async def event_generator():
        async for chunk in graph.astream(state, config=config):
            for node_name, node_output in chunk.items():
                payload = {
                    "node": node_name,
                    "data": _serialize(node_output),
                }
                yield f"data: {json.dumps(payload)}\n\n"
        yield 'data: {"node": "__end__", "data": {}}\n\n'

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control":    "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/chat/clarify")
async def clarify(req: ClarifyRequest):
    graph = get_graph()
    config = {"configurable": {"thread_id": req.thread_id}}

    checkpoint = await graph.aget_state(config)
    if checkpoint is None:
        return {"error": f"No session found for thread_id '{req.thread_id}'"}

    current_state = checkpoint.values
    patch = answer_clarification(
        current_state, req.clarification_id, req.answer
    )

    result = await graph.ainvoke(patch, config=config)
    return {
        "thread_id":  req.thread_id,
        "final_plan": result.get("final_plan"),
        "messages":   result.get("messages", []),
        "clarification_requests": [
            {"id": r.id, "agent": r.agent, "question": r.question}
            for r in result.get("clarification_requests", [])
            if r.answer is None
        ],
    }


@app.get("/chat/status/{thread_id}")
async def status(thread_id: str):
    graph = get_graph()
    config = {"configurable": {"thread_id": thread_id}}
    checkpoint = await graph.aget_state(config)
    if checkpoint is None:
        return {"error": f"No session found for thread_id '{thread_id}'"}
    s = checkpoint.values
    return {
        "thread_id":   thread_id,
        "venue":       s["venue"].status,
        "food":        s["food"].status,
        "schedule":    s["schedule"].status,
        "budget_check": s["budget_check"].status,
        "final_plan":  s.get("final_plan"),
        "clarification_requests": [
            {"id": r.id, "agent": r.agent, "question": r.question}
            for r in s.get("clarification_requests", [])
            if r.answer is None
        ],
    }


@app.get("/health")
async def health():
    return {"status": "healthy"}


# ---------------------------------------------------------------------------
# Serialisation helper
# ---------------------------------------------------------------------------

def _serialize(obj):
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_serialize(i) for i in obj]
    return obj