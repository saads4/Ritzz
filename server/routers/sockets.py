"""The two WebSocket endpoints: workspace events, and document editing."""
import logging
import uuid

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select

from ..config import settings
from ..db import SessionLocal
from ..models import ROLE_RANK, User, Workspace, WorkspaceMember
from ..realtime.collab import decode, documents, encode
from ..realtime.hub import Connection, hub
from ..security import read_token
from ..workspaces import store

log = logging.getLogger("ritzz.sockets")
router = APIRouter(tags=["realtime"])

# Close codes the browser client checks for.
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_BAD_REQUEST = 4400


def _authenticate(socket: WebSocket, workspace_id: str, token: str | None):
    """Resolve the member behind a socket handshake, or return None."""
    raw = token or socket.cookies.get(settings.session_cookie)
    user_id = read_token(raw) if raw else None
    if not user_id:
        return None
    with SessionLocal() as session:
        user = session.get(User, user_id)
        workspace = session.get(Workspace, workspace_id)
        if user is None or workspace is None:
            return None
        membership = session.scalar(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id == user_id,
            )
        )
        if membership is None:
            return None
        return {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "avatar_color": user.avatar_color,
            "role": membership.role,
        }


@router.websocket("/ws/workspace/{workspace_id}")
async def workspace_socket(
    socket: WebSocket, workspace_id: str, token: str | None = Query(default=None)
):
    """Presence, cursors, chat, tree changes and agent events for one member."""
    await socket.accept()
    identity = await run_in_threadpool(_authenticate, socket, workspace_id, token)
    if identity is None:
        await socket.close(code=CLOSE_FORBIDDEN, reason="Not a member of this workspace.")
        return

    connection = Connection(
        id=uuid.uuid4().hex,
        workspace_id=workspace_id,
        user_id=identity["id"],
        user=identity,
        socket=socket,
    )
    others = await hub.join(connection)
    await socket.send_json({
        "type": "presence.state",
        "payload": {
            "you": connection.presence(),
            "members": others,
            "role": identity["role"],
        },
    })
    try:
        while True:
            message = await socket.receive_json()
            kind = message.get("type")
            payload = message.get("payload") or {}
            if kind == "presence.update":
                await hub.update_presence(connection, payload)
            elif kind == "ping":
                await socket.send_json({"type": "pong", "payload": {}})
            else:
                log.debug("Ignoring unknown workspace message %r", kind)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.info("Workspace socket closed: %s", exc)
    finally:
        await hub.leave(connection)


@router.websocket("/ws/doc/{workspace_id}")
async def document_socket(
    socket: WebSocket,
    workspace_id: str,
    path: str = Query(min_length=1, max_length=1024),
    token: str | None = Query(default=None),
):
    """Collaborative editing of one file, as CRDT updates."""
    await socket.accept()
    identity = await run_in_threadpool(_authenticate, socket, workspace_id, token)
    if identity is None:
        await socket.close(code=CLOSE_FORBIDDEN, reason="Not a member of this workspace.")
        return
    try:
        relative = store.normalise(path)
    except store.WorkspacePathError as exc:
        await socket.close(code=CLOSE_BAD_REQUEST, reason=str(exc))
        return
    if not relative:
        await socket.close(code=CLOSE_BAD_REQUEST, reason="A file path is required.")
        return

    may_edit = ROLE_RANK.get(identity["role"], 0) >= ROLE_RANK["editor"]
    document = await documents.get(workspace_id, relative)
    socket_id = uuid.uuid4().hex
    document.sockets[socket_id] = socket

    # Hand the newcomer the whole document, then let it tell us what it has.
    await socket.send_json({
        "type": "sync",
        "update": encode(document.doc.get_update()),
        "path": relative,
        "can_edit": may_edit,
    })
    try:
        while True:
            message = await socket.receive_json()
            kind = message.get("type")
            if kind == "update":
                if not may_edit:
                    await socket.send_json({
                        "type": "rejected",
                        "reason": "Your role in this workspace is read-only.",
                    })
                    continue
                raw = message.get("update")
                if not isinstance(raw, str):
                    continue
                await documents.apply_client_update(
                    document, decode(raw), socket_id,
                    {"id": identity["id"], "name": identity["name"],
                     "avatar_color": identity["avatar_color"]},
                )
            elif kind == "state":
                # The client is reconnecting and only wants what it is missing.
                raw = message.get("state")
                missing = (
                    document.doc.get_update(decode(raw))
                    if isinstance(raw, str) else document.doc.get_update()
                )
                await socket.send_json({"type": "sync", "update": encode(missing),
                                        "path": relative, "can_edit": may_edit})
            elif kind == "save":
                if may_edit:
                    await documents.flush(document, force=True)
            elif kind == "ping":
                await socket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.info("Document socket for %s closed: %s", relative, exc)
    finally:
        document.sockets.pop(socket_id, None)
        await documents.close_if_idle(document)
