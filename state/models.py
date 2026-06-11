"""
state/models.py

Core Pydantic models stored in LangGraph state.

These are registered explicitly so LangGraph's msgpack checkpointer
does not emit deserialization warnings.  Set the env variable
LANGGRAPH_STRICT_MSGPACK=true to enforce this at runtime.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field


AgentStatus = Literal[
    "pending",
    "running",
    "completed",
    "failed",
    "needs_clarification",
]

A2AStatus = Literal[
    "queued",
    "delivered",
    "completed",
    "failed",
]


class AgentResult(BaseModel):
    status: AgentStatus = "pending"
    data: Optional[dict] = None
    error: Optional[str] = None
    attempts: int = 0
    started_at: Optional[datetime] = None
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )


class ClarificationRequest(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    agent: str
    question: str
    asked_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    answered_at: Optional[datetime] = None
    answer: Optional[str] = None


class A2AMessage(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    source: str
    target: str
    message_type: str
    payload_summary: str
    status: A2AStatus = "queued"
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    completed_at: Optional[datetime] = None