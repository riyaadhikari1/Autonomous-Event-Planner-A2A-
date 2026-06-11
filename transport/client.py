"""
transport/client.py

A2A transport layer.

Contract
--------
* Callers pass a pre-serialised JSON string (produced by a Pydantic model).
* The response artifact is returned as a plain dict; callers are responsible
  for deserialising it into the appropriate response model.

Retry policy
------------
* Transient network errors and 429/5xx HTTP errors are retried with
  exponential back-off (max _MAX_RETRIES attempts).
* ClarificationNeededRemote and AgentExecutionError are NOT retried —
  they propagate immediately.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import httpx
from google.protobuf.json_format import MessageToDict

from a2a.client.client import ClientConfig
from a2a.client.client_factory import create_client
from a2a.types import Message, Part, Role, SendMessageRequest

from shared.config import config_manager, settings
from shared.logging import get_logger
from shared.schemas.exceptions import AgentExecutionError, AgentUnavailableError

logger = get_logger(__name__)

_MAX_RETRIES = 3
_BASE_BACKOFF = 0.5
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_TERMINAL_STATES = {
    "TASK_STATE_COMPLETED",
    "TASK_STATE_FAILED",
    "TASK_STATE_CANCELED",
    "TASK_STATE_REJECTED",
}


class ClarificationNeededRemote(Exception):
    """Raised when a remote agent enters TASK_STATE_INPUT_REQUIRED."""

    def __init__(self, agent: str, question: str) -> None:
        self.agent = agent
        self.question = question
        super().__init__(f"{agent}: {question}")


async def send_and_wait(
    target: str,
    payload: str,                   # JSON-serialised Pydantic model
    timeout: float | None = None,
    max_retries: int = _MAX_RETRIES,
) -> dict:
    """
    Send *payload* to the named agent and wait for its artifact response.

    Parameters
    ----------
    target:
        Agent name as defined in config/agents.yaml.
    payload:
        A JSON string produced by ``SomeRequest.model_dump_json()``.
    timeout:
        Per-attempt timeout in seconds.  Defaults to settings.default_timeout.
    max_retries:
        Maximum number of attempts before raising AgentUnavailableError.

    Returns
    -------
    dict
        The raw artifact payload from the agent (caller validates with
        the appropriate response model).
    """
    timeout = timeout or settings.default_timeout
    last_exc: Exception | None = None

    for attempt in range(1, max_retries + 1):
        try:
            result = await _attempt(target, payload, timeout)
            if attempt > 1:
                logger.info(
                    "Agent '%s' succeeded after %d attempts", target, attempt
                )
            return result

        except ClarificationNeededRemote:
            raise  # never retry clarification requests

        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            last_exc = exc
            logger.warning(
                "Transient failure calling '%s' (attempt %d/%d): %s",
                target, attempt, max_retries, exc,
            )

        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in _RETRYABLE_STATUS_CODES:
                raise AgentExecutionError(
                    target, f"HTTP {exc.response.status_code}"
                ) from exc
            last_exc = exc
            logger.warning(
                "Retryable HTTP %d calling '%s' (attempt %d/%d)",
                exc.response.status_code, target, attempt, max_retries,
            )

        except (AgentExecutionError, AgentUnavailableError):
            raise

        if attempt < max_retries:
            await asyncio.sleep(_BASE_BACKOFF * (2 ** (attempt - 1)))

    raise AgentUnavailableError(target) from last_exc


async def _attempt(target: str, payload: str, timeout: float) -> dict:
    agents_cfg = config_manager.load("agents")
    try:
        endpoint = agents_cfg["agents"][target]["url"]
    except KeyError:
        raise KeyError(f"Agent '{target}' not found in config/agents.yaml")

    logger.debug("Sending to '%s': %.120s", target, payload)

    part = Part()
    part.text = payload          # JSON string — agent parses with model_validate_json

    msg = Message()
    msg.message_id = str(uuid4())
    msg.role = Role.Value("ROLE_USER")
    msg.parts.append(part)

    request = SendMessageRequest()
    request.message.CopyFrom(msg)

    artifact_payload: dict = {}

    async with httpx.AsyncClient(timeout=timeout) as http_client:
        client = await create_client(
            agent=endpoint,
            client_config=ClientConfig(streaming=True, httpx_client=http_client),
        )

        async for stream_response in client.send_message(request):
            response_dict = MessageToDict(
                stream_response, preserving_proto_field_name=False
            )

            artifact_update = response_dict.get("artifactUpdate")
            if artifact_update:
                for part_dict in artifact_update.get("artifact", {}).get("parts", []):
                    data = part_dict.get("data")
                    if isinstance(data, dict):
                        artifact_payload = data
                        break

            status_update = response_dict.get("statusUpdate")
            if not status_update:
                continue

            state = status_update.get("status", {}).get("state", "")

            if state == "TASK_STATE_INPUT_REQUIRED":
                parts = (
                    status_update.get("status", {})
                    .get("message", {})
                    .get("parts", [])
                )
                question = (
                    parts[0].get("text", "Additional information required")
                    if parts
                    else "Additional information required"
                )
                raise ClarificationNeededRemote(target, question)

            if state == "TASK_STATE_FAILED":
                raise AgentExecutionError(target, "agent reported TASK_STATE_FAILED")

            if state in _TERMINAL_STATES:
                break

    return artifact_payload