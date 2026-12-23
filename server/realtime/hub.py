"""One JSON WebSocket per member per workspace, plus the fan-out behind it.

Presence, workspace chat, file-tree changes and agent run events all travel on
this single connection. Collaborative document edits use their own binary
socket in `collab.py`, so the CRDT protocol stays separate from UI messages.

Request handlers run in FastAPI's thread pool, so they publish through
`publish` which hands the coroutine to the event loop captured at startup.
"""
import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket

log = logging.getLogger("ritzz.hub")


@dataclass
class Connection:
    """One open workspace socket."""

    id: str
    workspace_id: str
    user_id: str
    user: dict
    socket: WebSocket
    # What this member currently has open, for "who is editing which file".
    path: str = ""
    cursor: dict | None = None
    selection: dict | None = None
    joined_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def presence(self) -> dict:
        """The shape other collaborators see in the presence list."""
        return {
            "connection_id": self.id,
            "user": self.user,
            "path": self.path,
            "cursor": self.cursor,
            "selection": self.selection,
            "joined_at": self.joined_at.isoformat(),
        }


class Hub:
    """Tracks who is connected to each workspace and delivers messages."""

    def __init__(self) -> None:
        """Start with no rooms and no bound event loop."""
        self._rooms: dict[str, dict[str, Connection]] = {}
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Remember the serving loop so sync code can publish into it."""
        self._loop = loop

    async def join(self, connection: Connection) -> list[dict]:
        """Register a connection and return everyone already present."""
        async with self._lock:
            room = self._rooms.setdefault(connection.workspace_id, {})
            room[connection.id] = connection
            others = [item.presence() for item in room.values() if item.id != connection.id]
        await self.broadcast(
            connection.workspace_id,
            "presence.join",
            connection.presence(),
            exclude=connection.id,
        )
        return others

    async def leave(self, connection: Connection) -> None:
        """Remove a connection and tell the room it went away."""
        async with self._lock:
            room = self._rooms.get(connection.workspace_id, {})
            room.pop(connection.id, None)
            if not room:
                self._rooms.pop(connection.workspace_id, None)
        await self.broadcast(
            connection.workspace_id,
            "presence.leave",
            {"connection_id": connection.id, "user": connection.user},
            exclude=connection.id,
        )

    async def update_presence(self, connection: Connection, payload: dict) -> None:
        """Record where a collaborator is looking and pass it on."""
        if "path" in payload:
            connection.path = str(payload.get("path") or "")
        if "cursor" in payload:
            connection.cursor = payload.get("cursor")
        if "selection" in payload:
            connection.selection = payload.get("selection")
        await self.broadcast(
            connection.workspace_id, "presence.update", connection.presence(),
            exclude=connection.id,
        )

    def members(self, workspace_id: str) -> list[dict]:
        """Everyone currently connected to a workspace."""
        return [item.presence() for item in self._rooms.get(workspace_id, {}).values()]

    async def broadcast(
        self,
        workspace_id: str,
        message_type: str,
        payload: Any,
        exclude: str | None = None,
        audience: set[str] | None = None,
    ) -> None:
        """Send one message to a workspace, optionally to named users only."""
        room = list(self._rooms.get(workspace_id, {}).values())
        if not room:
            return
        envelope = {"type": message_type, "payload": payload}
        dead: list[Connection] = []
        for connection in room:
            if connection.id == exclude:
                continue
            if audience is not None and connection.user_id not in audience:
                continue
            try:
                await connection.socket.send_json(envelope)
            except Exception:
                dead.append(connection)
        for connection in dead:
            await self.leave(connection)

    def publish(
        self,
        workspace_id: str,
        message_type: str,
        payload: Any,
        audience: set[str] | None = None,
    ) -> None:
        """Broadcast from synchronous code, such as a REST handler."""
        if self._loop is None or self._loop.is_closed():
            return
        coroutine = self.broadcast(workspace_id, message_type, payload, audience=audience)
        try:
            asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        except RuntimeError as exc:  # loop shutting down
            log.debug("Dropped a %s broadcast: %s", message_type, exc)


hub = Hub()
