"""
shared/schemas/agent_messages.py

Typed Pydantic request and response contracts for every A2A agent boundary.

Rules:
- Every agent receives a model-validated JSON payload (no hand-crafted strings).
- Every agent returns a typed response that graph nodes can trust.
- Nothing is Optional unless the field is genuinely optional at the protocol level.
"""

from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field, model_validator


# ---------------------------------------------------------------------------
# Inbound request models  (graph → transport → agent)
# ---------------------------------------------------------------------------

class VenueRequest(BaseModel):
    attendees: int = Field(..., gt=0, le=10_000)
    budget: int = Field(..., gt=0)
    event_type: str = Field(..., min_length=1)
    running_total: int = Field(default=0, ge=0)
    approved: list[str] = Field(default_factory=list)


class FoodRequest(BaseModel):
    attendees: int = Field(..., gt=0, le=10_000)
    budget: int = Field(..., gt=0)
    running_total: int = Field(default=0, ge=0)
    approved: list[str] = Field(default_factory=list)


class BudgetRequest(BaseModel):
    category: str = Field(..., min_length=1)
    budget: int = Field(..., gt=0)
    # For incremental cost checks (venue / food)
    amount: int = Field(default=0, ge=0)
    # For final_check only
    total: int = Field(default=0, ge=0)
    running_total: int = Field(default=0, ge=0)
    approved: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_final_check(self) -> "BudgetRequest":
        if self.category == "final_check" and self.total == 0:
            raise ValueError("'total' must be set when category='final_check'")
        return self


class ScheduleRequest(BaseModel):
    attendees: int = Field(..., gt=0, le=10_000)
    event_type: str = Field(default="unspecified")
    # Populated once venue is confirmed — schedule uses this to contextualise
    # activity choices (e.g. outdoor activities only when amenities allow it).
    venue_name: Optional[str] = None
    venue_amenities: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Peer-to-peer request: food agent → venue agent
# ---------------------------------------------------------------------------

class VenueCapabilityRequest(BaseModel):
    """
    Sent by the food agent to the venue agent mid-execution.
    Asks whether the confirmed venue has a specific facility.
    """
    capability: str = Field(..., min_length=1)   # e.g. "kitchen", "outdoor"


class VenueCapabilityResponse(BaseModel):
    """
    Returned by the venue agent in response to a capability check.
    """
    capability: str
    available: bool
    note: Optional[str] = None   # e.g. "shared kitchen — caterers must bring own equipment"


# ---------------------------------------------------------------------------
# Outbound response models  (agent → transport → graph)
# ---------------------------------------------------------------------------

class VenueResponse(BaseModel):
    name: str
    price: int
    capacity: int
    address: str
    amenities: list[str] = Field(default_factory=list)
    running_total: Optional[int] = None
    approved_category: Optional[str] = None


class FoodResponse(BaseModel):
    vendor: str
    menu_type: str
    price_per_head: int
    total_cost: int
    rating: float
    dietary_options: list[str] = Field(default_factory=list)
    running_total: Optional[int] = None
    approved_category: Optional[str] = None


class BudgetResponse(BaseModel):
    status: str          # "approved" | "rejected"
    reason: str
    running_total: int
    remaining: int
    approved_category: Optional[str] = None


class ScheduleActivity(BaseModel):
    time: str
    activity: str
    duration_minutes: int


class ScheduleResponse(BaseModel):
    event_date: str = "TBD"
    total_duration_hours: float
    activities: list[ScheduleActivity]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_budget_response(raw: dict) -> BudgetResponse:
    """Safely coerce the raw dict returned by the budget agent."""
    return BudgetResponse.model_validate(raw)