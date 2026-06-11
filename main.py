from __future__ import annotations

import asyncio

import httpx
import uvicorn

from agents.coordinator.plan     import create_coordinator_app
from agents.venue.search         import create_venue_app
from agents.food.catering        import create_food_app
from agents.budget.check         import create_budget_app
from agents.schedule.timeline    import create_schedule_app

from app import app as fastapi_app
from shared.config import config_manager, settings
from shared.logging import get_logger

logger = get_logger(__name__)

AGENTS = [
    ("coordinator", 8000, create_coordinator_app),
    ("venue",       8001, create_venue_app),
    ("food",        8002, create_food_app),
    ("budget",      8003, create_budget_app),
    ("schedule",    8004, create_schedule_app),
]

_HEALTH_POLL_INTERVAL = 1.0   # seconds between health-check rounds
_HEALTH_MAX_ROUNDS    = 15    # give up after this many rounds
_HEALTH_INITIAL_WAIT  = 2.0   # let servers bind before first poll


async def _wait_for_agents() -> None:
    """Poll every agent's /health endpoint until all respond 200."""
    await asyncio.sleep(_HEALTH_INITIAL_WAIT)

    agent_urls: dict[str, str] = {
        name: data["url"]
        for name, data in config_manager.load("agents")["agents"].items()
    }
    healthy: set[str] = set()

    async with httpx.AsyncClient(timeout=3.0) as client:
        for _ in range(_HEALTH_MAX_ROUNDS):
            for name, url in agent_urls.items():
                if name in healthy:
                    continue
                try:
                    resp = await client.get(f"{url}/health")
                    if resp.status_code == 200:
                        healthy.add(name)
                        logger.info("Agent '%s' healthy", name)
                except Exception:
                    pass

            if len(healthy) == len(agent_urls):
                logger.info("All %d agents healthy", len(healthy))
                return

            await asyncio.sleep(_HEALTH_POLL_INTERVAL)

    missing = set(agent_urls) - healthy
    logger.warning("Proceeding with missing agents: %s", missing)


async def main() -> None:
    settings.validate_secrets()
    config_manager.preload_all()

    servers: list[uvicorn.Server] = []

    for name, port, factory in AGENTS:
        cfg = uvicorn.Config(
            app=factory(),
            host=settings.host,
            port=port,
            log_level=settings.log_level.lower(),
            lifespan="off",
        )
        server = uvicorn.Server(cfg)
        server.install_signal_handlers = False
        servers.append(server)
        logger.info("Prepared agent '%s' on port %d", name, port)

    api_cfg = uvicorn.Config(
        app=fastapi_app,
        host=settings.host,
        port=8080,
        log_level=settings.log_level.lower(),
        lifespan="off",
    )
    api_server = uvicorn.Server(api_cfg)
    api_server.install_signal_handlers = False

    all_tasks = (
        [asyncio.create_task(s.serve()) for s in servers]
        + [asyncio.create_task(api_server.serve())]
    )

    logger.info("API available at http://localhost:8080")
    logger.info("UI  available at http://localhost:8080/")

    await _wait_for_agents()

    try:
        await asyncio.gather(*all_tasks)
    finally:
        for task in all_tasks:
            task.cancel()
        await asyncio.gather(*all_tasks, return_exceptions=True)
        logger.info("All servers stopped")


if __name__ == "__main__":
    asyncio.run(main())