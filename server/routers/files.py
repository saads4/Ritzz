"""The workspace file tree, and reading and writing its contents."""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import activity
from ..db import get_session
from ..deps import Member, require_editor, workspace_member
from ..models import User, WorkspaceFile
from ..realtime.collab import documents
from ..realtime.hub import hub
from ..schemas import EntryCreate, EntryRename, FileWrite
from ..workspaces import store

router = APIRouter(prefix="/api/workspaces/{workspace_id}/files", tags=["files"])


def _handle_path_errors(exc: Exception, path: str) -> HTTPException:
    """Turn store errors into the right HTTP response."""
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, f"{path} does not exist.")
    if isinstance(exc, FileExistsError):
        return HTTPException(status.HTTP_409_CONFLICT, f"{path} already exists.")
    if isinstance(exc, store.WorkspacePathError):
        return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))
    return HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, str(exc))


@router.get("")
async def file_tree(
    member: Member = Depends(workspace_member), session: Session = Depends(get_session)
):
    """The nested tree, with who last changed each file."""
    tree = await run_in_threadpool(store.build_tree, member.workspace.id)
    rows = session.scalars(
        select(WorkspaceFile).where(WorkspaceFile.workspace_id == member.workspace.id)
    ).all()
    editor_ids = {row.updated_by for row in rows if row.updated_by}
    names = {
        user.id: user.name
        for user in session.scalars(select(User).where(User.id.in_(editor_ids))).all()
    } if editor_ids else {}
    metadata = {
        row.path: {
            "updated_at": row.updated_at.isoformat(),
            "updated_by": row.updated_by,
            "updated_by_name": names.get(row.updated_by),
            "size": row.size,
        }
        for row in rows
    }
    return {"tree": tree, "metadata": metadata, "role": member.role}


@router.get("/content")
async def read_file(
    path: str = Query(min_length=1, max_length=1024),
    member: Member = Depends(workspace_member),
):
    """Read one file, preferring the live document when it is being edited."""
    live = documents.peek(member.workspace.id, path)
    if live is not None:
        return {"path": store.normalise(path), "content": live.content(), "live": True}
    try:
        content = await run_in_threadpool(store.read_text, member.workspace.id, path)
    except Exception as exc:
        raise _handle_path_errors(exc, path) from exc
    return {"path": store.normalise(path), "content": content, "live": False}


@router.put("/content")
async def write_file(
    payload: FileWrite,
    member: Member = Depends(require_editor),
    session: Session = Depends(get_session),
):
    """Save a file. Goes through the shared document so nothing is clobbered."""
    try:
        document = await documents.apply_server_text(
            member.workspace.id, payload.path, payload.content,
            {"id": member.user.id, "name": member.user.name}, reason="save",
        )
        await documents.flush(document, force=True)
    except Exception as exc:
        raise _handle_path_errors(exc, payload.path) from exc
    store.touch_metadata(
        session, member.workspace.id, payload.path, payload.content, member.user.id
    )
    session.commit()
    return {"path": store.normalise(payload.path), "saved": True}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_entry(
    payload: EntryCreate,
    member: Member = Depends(require_editor),
    session: Session = Depends(get_session),
):
    """Create an empty file or a folder."""
    try:
        relative = await run_in_threadpool(
            store.create_entry, member.workspace.id, payload.path, payload.type
        )
    except Exception as exc:
        raise _handle_path_errors(exc, payload.path) from exc
    if payload.type == "file":
        store.touch_metadata(session, member.workspace.id, relative, "", member.user.id)
    activity.record(
        session, member.workspace.id, member.user.id, "file.created",
        f"{member.user.name} created {relative}", {"path": relative},
    )
    session.commit()
    hub.publish(
        member.workspace.id, "tree.changed",
        {"action": "created", "path": relative, "type": payload.type,
         "by": member.user.name},
    )
    return {"path": relative, "type": payload.type}


@router.patch("")
async def rename_entry(
    payload: EntryRename,
    member: Member = Depends(require_editor),
    session: Session = Depends(get_session),
):
    """Rename or move a path."""
    try:
        relative = await run_in_threadpool(
            store.rename_entry, member.workspace.id, payload.path, payload.new_path
        )
    except Exception as exc:
        raise _handle_path_errors(exc, payload.path) from exc
    await documents.rename(member.workspace.id, payload.path, relative)
    old = store.normalise(payload.path)
    record = session.query(WorkspaceFile).filter_by(
        workspace_id=member.workspace.id, path=old
    ).one_or_none()
    if record is not None:
        record.path = relative
        record.updated_by = member.user.id
    activity.record(
        session, member.workspace.id, member.user.id, "file.renamed",
        f"{member.user.name} renamed {old} to {relative}",
        {"path": relative, "previous_path": old},
    )
    session.commit()
    hub.publish(
        member.workspace.id, "tree.changed",
        {"action": "renamed", "path": relative, "previous_path": old,
         "by": member.user.name},
    )
    return {"path": relative, "previous_path": old}


@router.delete("")
async def delete_entry(
    path: str = Query(min_length=1, max_length=1024),
    member: Member = Depends(require_editor),
    session: Session = Depends(get_session),
):
    """Delete a file or a whole folder."""
    try:
        removed = await run_in_threadpool(store.delete_entry, member.workspace.id, path)
    except Exception as exc:
        raise _handle_path_errors(exc, path) from exc
    for gone in removed:
        await documents.forget(member.workspace.id, gone)
        record = session.query(WorkspaceFile).filter_by(
            workspace_id=member.workspace.id, path=gone
        ).one_or_none()
        if record is not None:
            session.delete(record)
    activity.record(
        session, member.workspace.id, member.user.id, "file.deleted",
        f"{member.user.name} deleted {store.normalise(path)}",
        {"path": store.normalise(path), "removed": removed},
    )
    session.commit()
    hub.publish(
        member.workspace.id, "tree.changed",
        {"action": "deleted", "path": store.normalise(path), "removed": removed,
         "by": member.user.name},
    )
    return {"removed": removed}
