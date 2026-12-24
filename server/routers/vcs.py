"""Version control endpoints: status, commits, branches and diffs.

Every read and write here flushes the live documents first, so a commit records
what people have actually typed rather than the last debounced save, and a
checkout lands in the shared documents instead of behind the editors' backs.
"""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from .. import activity
from ..db import get_session
from ..deps import Member, require_editor, workspace_member
from ..realtime.collab import documents
from ..realtime.hub import hub
from ..schemas import BranchCreate, CommitCreate
from ..vcs import service
from ..workspaces import store

router = APIRouter(prefix="/api/workspaces/{workspace_id}/vcs", tags=["vcs"])


def _branch_or_default(member: Member, branch: str | None) -> str:
    """Fall back to the workspace's current branch."""
    return (branch or member.workspace.default_branch or "main").strip()


@router.get("/status")
async def working_status(
    branch: str | None = Query(default=None, max_length=120),
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """What has changed in the working tree since the branch head."""
    await documents.flush_workspace(member.workspace.id)
    name = _branch_or_default(member, branch)
    result = await run_in_threadpool(
        service.status, session, member.workspace.id, name
    )
    result["branches"] = [
        service.branch_out(session, row)
        for row in service.branch_names(session, member.workspace.id)
    ]
    result["default_branch"] = member.workspace.default_branch
    return result


@router.get("/diff")
async def working_diff(
    path: str = Query(min_length=1, max_length=1024),
    branch: str | None = Query(default=None, max_length=120),
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """A unified diff for one path against the branch head."""
    await documents.flush_workspace(member.workspace.id)
    return await run_in_threadpool(
        service.diff_working, session, member.workspace.id,
        _branch_or_default(member, branch), path,
    )


@router.get("/commits")
def commit_log(
    branch: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=200),
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """A branch's commit history."""
    return service.commit_log(
        session, member.workspace.id, _branch_or_default(member, branch), limit
    )


@router.get("/commits/{commit_id}")
def commit_detail(
    commit_id: str,
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """One commit with a per-file diff against its parent."""
    try:
        return service.commit_detail(session, member.workspace.id, commit_id)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/commits", status_code=status.HTTP_201_CREATED)
async def create_commit(
    payload: CommitCreate,
    member: Member = Depends(require_editor),
    session: Session = Depends(get_session),
):
    """Record the current working tree as a commit."""
    await documents.flush_workspace(member.workspace.id)
    name = _branch_or_default(member, payload.branch)
    try:
        result = service.create_commit(
            session,
            workspace_id=member.workspace.id,
            branch=name,
            author_id=member.user.id,
            message=payload.message.strip(),
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    activity.record(
        session, member.workspace.id, member.user.id, "vcs.commit",
        f"{member.user.name} committed to {name}: {payload.message.strip()[:120]}",
        {"commit_id": result["id"], "branch": name,
         "changed_files": len(result["changes"])},
    )
    session.commit()
    hub.publish(
        member.workspace.id, "vcs.changed",
        {"action": "commit", "branch": name, "commit_id": result["id"],
         "by": member.user.name},
    )
    return result


@router.get("/branches")
def list_branches(
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """Every branch, and which one the workspace is on."""
    return {
        "current": member.workspace.default_branch,
        "branches": [
            service.branch_out(session, row)
            for row in service.branch_names(session, member.workspace.id)
        ],
    }


@router.post("/branches", status_code=status.HTTP_201_CREATED)
def create_branch(
    payload: BranchCreate,
    member: Member = Depends(require_editor),
    session: Session = Depends(get_session),
):
    """Start a new branch from an existing one."""
    source = _branch_or_default(member, payload.from_branch)
    try:
        result = service.create_branch(
            session, member.workspace.id, payload.name, source, member.user.id
        )
    except FileExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    activity.record(
        session, member.workspace.id, member.user.id, "vcs.branch",
        f"{member.user.name} created the branch {result['name']} from {source}",
        {"branch": result["name"], "from": source},
    )
    session.commit()
    hub.publish(
        member.workspace.id, "vcs.changed",
        {"action": "branch", "branch": result["name"], "by": member.user.name},
    )
    return result


@router.post("/branches/{branch}/checkout")
async def checkout_branch(
    branch: str,
    member: Member = Depends(require_editor),
    session: Session = Depends(get_session),
):
    """Move the working tree onto another branch.

    Uncommitted work would be lost, so this refuses while the tree is dirty
    rather than quietly discarding it.
    """
    await documents.flush_workspace(member.workspace.id)
    current = _branch_or_default(member, None)
    state = service.status(session, member.workspace.id, current)
    if not state["clean"] and branch != current:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Commit or discard the current changes before switching branch.",
        )
    try:
        files = service.checkout_files(session, member.workspace.id, branch)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    existing = await run_in_threadpool(store.snapshot, member.workspace.id)
    actor = {"id": member.user.id, "name": member.user.name, "avatar_color": "#0a84ff"}
    for path in sorted(set(existing) - set(files)):
        await run_in_threadpool(store.delete_entry, member.workspace.id, path)
        await documents.forget(member.workspace.id, path)
    for path, content in sorted(files.items()):
        if existing.get(path) == content:
            continue
        document = await documents.apply_server_text(
            member.workspace.id, path, content, actor, reason="checkout"
        )
        await documents.flush(document, force=True)

    service.set_default_branch(session, member.workspace.id, branch)
    activity.record(
        session, member.workspace.id, member.user.id, "vcs.checkout",
        f"{member.user.name} switched the workspace to {branch}",
        {"branch": branch},
    )
    session.commit()
    hub.publish(
        member.workspace.id, "vcs.changed",
        {"action": "checkout", "branch": branch, "by": member.user.name},
    )
    hub.publish(
        member.workspace.id, "tree.changed",
        {"action": "checkout", "branch": branch, "by": member.user.name},
    )
    return {"branch": branch, "files": len(files)}
