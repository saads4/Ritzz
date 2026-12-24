"""RITZZ agent sessions: messages, live events, approvals and project insight.

A session is one conversation with the agent about one workspace. Messages are
persisted as they happen, so a refresh replays the transcript and the live
stream only has to carry what is new. The stream is Server-Sent Events: the
traffic is one-way, every browser supports it without a library, and the
existing workspace WebSocket stays free for presence and editing.
"""
import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from .. import activity
from ..agentcore.runner import runner
from ..config import settings
from ..db import get_session
from ..deps import Member, require_editor, workspace_member
from ..harness_bridge import CodebaseError, agents as harness_agents, harness_runtime
from ..models import (
    AgentMessage, AgentSession, AgentTask, ApprovalRequest, User, utcnow,
)
from ..realtime.collab import documents
from ..realtime.hub import hub
from ..schemas import AgentPrompt, ApprovalDecision, SessionCreate

log = logging.getLogger("ritzz.agent.api")
router = APIRouter(prefix="/api/workspaces/{workspace_id}/agent", tags=["agent"])

# How long the stream waits before sending a keep-alive comment.
HEARTBEAT_SECONDS = 20.0


def _visible(session: Session, member: Member, row: AgentSession) -> bool:
    """A private session is only its author's; a shared one is the workspace's."""
    return row.visibility == "shared" or row.created_by == member.user.id


def _load_session(
    session: Session, member: Member, session_id: str
) -> AgentSession:
    """Fetch one session this member may see, or refuse the request."""
    row = session.get(AgentSession, session_id)
    if row is None or row.workspace_id != member.workspace.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That session does not exist.")
    if not _visible(session, member, row):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "That session is private to its author."
        )
    return row


def _session_out(session: Session, row: AgentSession, names: dict) -> dict:
    """The session shape the panel's list shows."""
    live = runner.active(row.id)
    return {
        "id": row.id,
        "title": row.title,
        "visibility": row.visibility,
        "status": "running" if live else row.status,
        "created_by": row.created_by,
        "created_by_name": names.get(row.created_by, "Someone"),
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
        "last_run_id": row.last_run_id,
    }


def _message_out(row: AgentMessage) -> dict:
    """One transcript entry, flattened the way the panel reads it."""
    data = row.data or {}
    return {
        "id": row.id,
        "role": row.role,
        "kind": row.kind,
        "author_id": row.author_id,
        "message": row.content,
        "at": row.created_at.isoformat(),
        **{key: value for key, value in data.items()
           if key not in {"id", "message"}},
    }


# ---- sessions ------------------------------------------------------------


@router.get("/sessions")
def list_sessions(
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """Every session in this workspace the caller may open."""
    rows = session.scalars(
        select(AgentSession)
        .where(AgentSession.workspace_id == member.workspace.id)
        .order_by(desc(AgentSession.updated_at))
    ).all()
    visible = [row for row in rows if _visible(session, member, row)]
    author_ids = {row.created_by for row in visible}
    names = {
        user.id: user.name
        for user in session.scalars(select(User).where(User.id.in_(author_ids))).all()
    } if author_ids else {}
    return [_session_out(session, row, names) for row in visible]


@router.post("/sessions", status_code=status.HTTP_201_CREATED)
def create_session(
    payload: SessionCreate,
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """Start a new conversation with RITZZ about this workspace."""
    visibility = payload.visibility if payload.visibility in {"shared", "private"} else "shared"
    row = AgentSession(
        workspace_id=member.workspace.id,
        created_by=member.user.id,
        title=payload.title.strip() or "New session",
        visibility=visibility,
    )
    session.add(row)
    session.commit()
    if visibility == "shared":
        hub.publish(
            member.workspace.id, "agent.session",
            {"action": "created", "session_id": row.id, "title": row.title,
             "by": member.user.name},
        )
    return _session_out(session, row, {member.user.id: member.user.name})


@router.get("/sessions/{session_id}")
def read_session(
    session_id: str,
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """A session with its transcript, tasks and outstanding approvals."""
    row = _load_session(session, member, session_id)
    messages = session.scalars(
        select(AgentMessage)
        .where(AgentMessage.session_id == session_id)
        .order_by(AgentMessage.id)
    ).all()
    tasks = session.scalars(
        select(AgentTask).where(AgentTask.session_id == session_id)
    ).all()
    approvals = session.scalars(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.session_id == session_id,
            ApprovalRequest.status == "pending",
        )
        .order_by(ApprovalRequest.created_at)
    ).all()
    names = {member.user.id: member.user.name}
    author = session.get(User, row.created_by)
    if author is not None:
        names[author.id] = author.name
    return {
        "session": _session_out(session, row, names),
        "messages": [_message_out(item) for item in messages],
        "tasks": [
            {
                "id": task.task_id, "name": task.name, "description": task.description,
                "status": task.status, "attempts": task.attempts, "error": task.error,
                "affected_files": task.affected_files or [],
                "dependencies": task.dependencies or [],
            }
            for task in tasks
        ],
        "approvals": [_approval_out(item) for item in approvals],
        "running": runner.active(session_id) is not None,
    }


@router.patch("/sessions/{session_id}")
def rename_session(
    session_id: str,
    payload: SessionCreate,
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """Rename a session, or change who can see it."""
    row = _load_session(session, member, session_id)
    if row.created_by != member.user.id:
        member.require("admin", "change someone else's session")
    row.title = payload.title.strip() or row.title
    if payload.visibility in {"shared", "private"}:
        row.visibility = payload.visibility
    session.commit()
    return _session_out(session, row, {member.user.id: member.user.name})


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_session(
    session_id: str,
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """Delete a session and its transcript."""
    row = _load_session(session, member, session_id)
    if row.created_by != member.user.id:
        member.require("admin", "delete someone else's session")
    if runner.active(session_id) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Stop the running request before deleting this session."
        )
    session.delete(row)
    session.commit()


# ---- running the agent ---------------------------------------------------


@router.post("/sessions/{session_id}/messages", status_code=status.HTTP_202_ACCEPTED)
async def send_message(
    session_id: str,
    payload: AgentPrompt,
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """Send a request to RITZZ and start a run against this workspace."""
    row = _load_session(session, member, session_id)
    if runner.active(session_id) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "RITZZ is still working on the previous request."
        )
    session.add(
        AgentMessage(
            session_id=session_id,
            role="user",
            kind="message",
            author_id=member.user.id,
            content=payload.message,
            data={"author_name": member.user.name},
        )
    )
    if row.title in {"New session", ""}:
        row.title = payload.message.strip().splitlines()[0][:80]
    row.updated_at = utcnow()
    session.commit()

    if row.visibility == "shared":
        hub.publish(
            member.workspace.id, "agent.message",
            {"session_id": session_id, "role": "user", "message": payload.message,
             "by": member.user.name},
        )
    try:
        run = await runner.start(
            session_id=session_id,
            workspace_id=member.workspace.id,
            actor=member.as_actor(),
            prompt=payload.message,
            resume_task_id=payload.resume_task_id,
        )
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return run.describe()


@router.post("/sessions/{session_id}/cancel")
def cancel_run(
    session_id: str,
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """Ask a running request to stop."""
    _load_session(session, member, session_id)
    return {"cancelled": runner.cancel(session_id)}


@router.get("/sessions/{session_id}/stream")
async def stream_session(
    session_id: str,
    request: Request,
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """Live agent events for one session, as Server-Sent Events."""
    _load_session(session, member, session_id)
    queue = runner.subscribe(session_id)

    async def events():
        """Drain the run's queue until the client goes away."""
        yield ": connected\n\n"
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"data: {json.dumps(event, default=str)}\n\n"
        finally:
            runner.unsubscribe(session_id, queue)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---- approvals -----------------------------------------------------------


def _approval_out(row: ApprovalRequest) -> dict:
    """One pending or decided change, with its diff."""
    preview = row.preview or {}
    return {
        "id": row.id,
        "session_id": row.session_id,
        "change_id": row.change_id,
        "tool": row.tool,
        "path": row.path,
        "reason": row.reason,
        "diff": row.diff,
        "arguments": row.arguments or {},
        "additions": preview.get("additions", 0),
        "deletions": preview.get("deletions", 0),
        "graph_impact": preview.get("graph_impact", []),
        "status": row.status,
        "requested_by": row.requested_by,
        "decided_by": row.decided_by,
        "note": row.note,
        "created_at": row.created_at.isoformat(),
    }


@router.get("/approvals")
def list_approvals(
    pending_only: bool = Query(default=True),
    limit: int = Query(default=50, ge=1, le=200),
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """Changes RITZZ is waiting on, newest first."""
    query = select(ApprovalRequest).where(
        ApprovalRequest.workspace_id == member.workspace.id
    )
    if pending_only:
        query = query.where(ApprovalRequest.status == "pending")
    rows = session.scalars(
        query.order_by(desc(ApprovalRequest.created_at)).limit(limit)
    ).all()
    return [_approval_out(row) for row in rows]


@router.post("/approvals/{approval_id}")
def decide_approval(
    approval_id: str,
    payload: ApprovalDecision,
    member: Member = Depends(require_editor),
    session: Session = Depends(get_session),
):
    """Accept or reject one proposed change.

    Only the run that asked can apply it, so a decision made after the run has
    gone (a restart, or a review that timed out) is recorded and reported as
    such rather than silently doing nothing.
    """
    row = session.get(ApprovalRequest, approval_id)
    if row is None or row.workspace_id != member.workspace.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That request does not exist.")
    if row.status != "pending":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"That change was already {row.status}.",
        )
    delivered = runner.decide(approval_id, payload.approved)
    row.status = "approved" if payload.approved else "rejected"
    row.decided_by = member.user.id
    row.decided_at = utcnow()
    row.note = payload.note
    if payload.approved and delivered:
        row.applied_at = utcnow()
    activity.record(
        session, member.workspace.id, member.user.id,
        "agent.approval",
        f"{member.user.name} {row.status} RITZZ's change to {row.path or row.tool}",
        {"approval_id": approval_id, "path": row.path, "tool": row.tool},
    )
    session.commit()
    hub.publish(
        member.workspace.id, "agent.approval",
        {"approval_id": approval_id, "status": row.status, "path": row.path,
         "session_id": row.session_id, "by": member.user.name},
    )
    return {
        **_approval_out(row),
        "delivered": delivered,
        "detail": (
            None if delivered
            else "The run that requested this change is no longer waiting, so "
                 "nothing was applied."
        ),
    }


# ---- project intelligence -------------------------------------------------


@router.get("/insight/graph")
async def knowledge_graph(
    file_filter: str = Query(default="", max_length=200),
    node_type: str = Query(default="", max_length=40),
    member: Member = Depends(workspace_member),
):
    """The AST knowledge graph for this workspace, as nodes and edges."""
    await documents.flush_workspace(member.workspace.id)

    def build() -> dict:
        """Refresh the graph on a worker thread and snapshot it.

        The harness caches one knowledge base per workspace root; reusing it
        avoids opening a second Chroma client on the same directory while a
        run may be holding the first.
        """
        root = settings.workspace_path(member.workspace.id)
        with harness_runtime.bind(root=root, actor=member.as_actor()):
            knowledge = harness_agents.get_codebase()
            refresh = knowledge.refresh_graph()
            snapshot = knowledge.graph_snapshot(
                file_filter=file_filter, node_type=node_type
            )
            return {"refresh": refresh, **snapshot}

    try:
        return await run_in_threadpool(build)
    except CodebaseError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"The knowledge graph is unavailable: {exc}",
        ) from exc


@router.get("/insight/patches")
async def patch_history(
    limit: int = Query(default=30, ge=1, le=200),
    member: Member = Depends(workspace_member),
):
    """Recent agent patches for this workspace, with their rollback ids."""
    def read() -> list:
        """Read the harness's own patch history for this workspace."""
        root = settings.workspace_path(member.workspace.id)
        with harness_runtime.bind(root=root, actor=member.as_actor()):
            return harness_agents.get_history().list_patches(limit)

    try:
        return await run_in_threadpool(read)
    except Exception as exc:
        log.warning("Could not read patch history: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Patch history is unavailable: {exc}",
        ) from exc
