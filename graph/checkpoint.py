"""
graph/checkpoint.py

Thread-safe SQLite checkpointer for LangGraph.

SafeSqliteSaver wraps the built-in SqliteSaver with an asyncio write lock
so concurrent aput / aput_writes calls from parallel agent nodes don't
corrupt the checkpoint database.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, AsyncIterator, Iterator

from langgraph.checkpoint.base import BaseCheckpointSaver, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.sqlite import SqliteSaver

from shared.logging import get_logger

logger = get_logger(__name__)


class SafeSqliteSaver(BaseCheckpointSaver):
    """
    Async-safe wrapper around SqliteSaver.

    SQLite does not support concurrent writes from multiple coroutines in
    the same process.  This wrapper serialises all writes through a single
    asyncio.Lock while leaving reads un-locked (SqliteSaver is read-safe).
    """

    def __init__(self, conn_string: str) -> None:
        self._cm = SqliteSaver.from_conn_string(conn_string)
        self._inner = self._cm.__enter__()
        self._write_lock = asyncio.Lock()
        logger.info("SafeSqliteSaver initialised at %s", conn_string)

    # ------------------------------------------------------------------
    # Synchronous interface (required by BaseCheckpointSaver)
    # ------------------------------------------------------------------

    def get(self, config: Any, *, filter: Any = None) -> Checkpoint | None:
        return self._inner.get(config, filter=filter)

    def get_tuple(self, config: Any) -> Any:
        return self._inner.get_tuple(config)

    def list(
        self,
        config: Any,
        *,
        filter: Any = None,
        before: Any = None,
        limit: Any = None,
    ) -> Iterator:
        return self._inner.list(
            config, filter=filter, before=before, limit=limit
        )

    def put(
        self,
        config: Any,
        checkpoint: Any,
        metadata: CheckpointMetadata,
        new_versions: Any,
    ) -> Any:
        return self._inner.put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config: Any, writes: Any, task_id: Any) -> Any:
        return self._inner.put_writes(config, writes, task_id)

    # ------------------------------------------------------------------
    # Async interface (used by graph.ainvoke / astream)
    # ------------------------------------------------------------------

    async def aget(self, config: Any, *, filter: Any = None) -> Checkpoint | None:
        return self._inner.get(config, filter=filter)

    async def aget_tuple(self, config: Any) -> Any:
        return self._inner.get_tuple(config)

    async def alist(
        self,
        config: Any,
        *,
        filter: Any = None,
        before: Any = None,
        limit: Any = None,
    ) -> AsyncIterator:
        for item in self._inner.list(
            config, filter=filter, before=before, limit=limit
        ):
            yield item

    async def aput(
        self,
        config: Any,
        checkpoint: Any,
        metadata: CheckpointMetadata,
        new_versions: Any,
    ) -> Any:
        async with self._write_lock:
            return self._inner.put(config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self, config: Any, writes: Any, task_id: Any
    ) -> Any:
        async with self._write_lock:
            return self._inner.put_writes(config, writes, task_id)

    # ------------------------------------------------------------------

    def close(self) -> None:
        self._cm.__exit__(None, None, None)


def make_checkpointer(db_path: str) -> SafeSqliteSaver:
    """Create parent directories if needed and return a SafeSqliteSaver."""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    return SafeSqliteSaver(db_path)