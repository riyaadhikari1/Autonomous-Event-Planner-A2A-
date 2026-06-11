"""
shared/schemas/exceptions.py

Domain exceptions for agent communication failures.
"""


class AgentUnavailableError(Exception):
    """Raised when an agent cannot be reached after all retry attempts."""

    def __init__(self, agent_name: str) -> None:
        self.agent_name = agent_name
        super().__init__(f"Agent '{agent_name}' is unavailable")


class AgentExecutionError(Exception):
    """Raised when an agent reports a terminal failure."""

    def __init__(self, agent_name: str, message: str) -> None:
        self.agent_name = agent_name
        super().__init__(f"Execution failed for '{agent_name}': {message}")