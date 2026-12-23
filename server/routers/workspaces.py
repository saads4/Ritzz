"""Workspaces and the people in them."""
import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import activity
from ..db import get_session
from ..deps import Member, current_user, require_admin, workspace_member
from ..models import (
    Branch, Invitation, ROLE_RANK, User, Workspace, WorkspaceMember,
)
from ..realtime.hub import hub
from ..schemas import (
    MemberInvite, MemberOut, RoleChange, WorkspaceCreate, WorkspaceOut, WorkspaceUpdate,
)
from ..workspaces import store

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])

# A new workspace starts with something runnable rather than an empty tree.
STARTER_FILES = {
    "main.py": (
        '"""A starting point — press Run, or ask RITZZ to build something."""\n\n\n'
        "def greet(name: str) -> str:\n"
        '    """Return a short greeting."""\n'
        '    return f"Hello, {name}!"\n\n\n'
        'if __name__ == "__main__":\n'
        '    print(greet("world"))\n'
    ),
    "README.md": "# New workspace\n\nInvite collaborators, then ask RITZZ what to build.\n",
}


def _member_count(session: Session, workspace_id: str) -> int:
    """How many people share this workspace."""
    return session.scalar(
        select(func.count()).select_from(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id
        )
    ) or 0


def _as_out(session: Session, workspace: Workspace, role: str) -> WorkspaceOut:
    """Serialise a workspace with the caller's own role attached."""
    return WorkspaceOut(
        id=workspace.id,
        name=workspace.name,
        description=workspace.description,
        owner_id=workspace.owner_id,
        default_branch=workspace.default_branch,
        role=role,
        member_count=_member_count(session, workspace.id),
        created_at=workspace.created_at,
        updated_at=workspace.updated_at,
    )


@router.get("", response_model=list[WorkspaceOut])
def list_workspaces(
    session: Session = Depends(get_session), user: User = Depends(current_user)
):
    """Every workspace the caller belongs to, most recent first."""
    rows = session.execute(
        select(Workspace, WorkspaceMember.role)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user.id, Workspace.archived.is_(False))
        .order_by(Workspace.updated_at.desc())
    ).all()
    return [_as_out(session, workspace, role) for workspace, role in rows]


@router.post("", response_model=WorkspaceOut, status_code=status.HTTP_201_CREATED)
def create_workspace(
    payload: WorkspaceCreate,
    session: Session = Depends(get_session),
    user: User = Depends(current_user),
):
    """Create a workspace, its working tree, and its first branch."""
    workspace = Workspace(
        name=payload.name.strip(),
        description=payload.description.strip(),
        owner_id=user.id,
    )
    session.add(workspace)
    session.flush()
    session.add(
        WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner")
    )
    session.add(
        Branch(
            workspace_id=workspace.id,
            name=workspace.default_branch,
            created_by=user.id,
        )
    )
    store.workspace_root(workspace.id)
    if payload.template == "starter":
        for path, content in STARTER_FILES.items():
            store.write_text(workspace.id, path, content)
            store.touch_metadata(session, workspace.id, path, content, user.id)
    activity.record(
        session, workspace.id, user.id, "workspace.created",
        f"{user.name} created the workspace", announce=False,
    )
    session.commit()
    return _as_out(session, workspace, "owner")


@router.get("/{workspace_id}", response_model=WorkspaceOut)
def get_workspace(
    member: Member = Depends(workspace_member), session: Session = Depends(get_session)
):
    """One workspace, as seen by the caller."""
    return _as_out(session, member.workspace, member.role)


@router.patch("/{workspace_id}", response_model=WorkspaceOut)
def update_workspace(
    payload: WorkspaceUpdate,
    member: Member = Depends(require_admin),
    session: Session = Depends(get_session),
):
    """Rename a workspace or change its description."""
    if payload.name is not None:
        member.workspace.name = payload.name.strip()
    if payload.description is not None:
        member.workspace.description = payload.description.strip()
    activity.record(
        session, member.workspace.id, member.user.id, "workspace.updated",
        f"{member.user.name} updated the workspace settings",
    )
    session.commit()
    hub.publish(
        member.workspace.id, "workspace.updated",
        {"name": member.workspace.name, "description": member.workspace.description},
    )
    return _as_out(session, member.workspace, member.role)


@router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_workspace(
    member: Member = Depends(workspace_member), session: Session = Depends(get_session)
):
    """Delete a workspace and its working tree. Owners only."""
    if member.role != "owner":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the workspace owner can delete it."
        )
    workspace_id = member.workspace.id
    hub.publish(workspace_id, "workspace.deleted", {"id": workspace_id})
    session.delete(member.workspace)
    session.commit()
    store.remove_workspace(workspace_id)


@router.get("/{workspace_id}/members", response_model=list[MemberOut])
def list_members(
    member: Member = Depends(workspace_member), session: Session = Depends(get_session)
):
    """Everyone with access to this workspace."""
    rows = session.execute(
        select(WorkspaceMember, User)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == member.workspace.id)
    ).all()
    ordered = sorted(rows, key=lambda row: -ROLE_RANK.get(row[0].role, 0))
    return [
        MemberOut(
            user_id=user.id,
            name=user.name,
            email=user.email,
            avatar_color=user.avatar_color,
            role=membership.role,
            joined_at=membership.created_at,
        )
        for membership, user in ordered
    ]


@router.post("/{workspace_id}/members", status_code=status.HTTP_201_CREATED)
def invite_member(
    payload: MemberInvite,
    member: Member = Depends(require_admin),
    session: Session = Depends(get_session),
):
    """Add a collaborator, or hold an invitation until they sign up."""
    if ROLE_RANK[payload.role] > ROLE_RANK[member.role]:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"You cannot grant a role above your own ({member.role}).",
        )
    email = payload.email.lower().strip()
    invitee = session.scalar(select(User).where(func.lower(User.email) == email))
    if invitee is None:
        existing = session.scalar(
            select(Invitation).where(
                Invitation.workspace_id == member.workspace.id,
                func.lower(Invitation.email) == email,
                Invitation.accepted_at.is_(None),
            )
        )
        if existing:
            existing.role = payload.role
        else:
            session.add(
                Invitation(
                    workspace_id=member.workspace.id,
                    email=email,
                    role=payload.role,
                    token=secrets.token_urlsafe(24),
                    invited_by=member.user.id,
                )
            )
        activity.record(
            session, member.workspace.id, member.user.id, "member.invited",
            f"{member.user.name} invited {email} as {payload.role}",
        )
        session.commit()
        return {"status": "invited", "email": email, "role": payload.role}

    already = session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == member.workspace.id,
            WorkspaceMember.user_id == invitee.id,
        )
    )
    if already:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"{invitee.name} is already a member."
        )
    session.add(
        WorkspaceMember(
            workspace_id=member.workspace.id,
            user_id=invitee.id,
            role=payload.role,
            invited_by=member.user.id,
        )
    )
    activity.record(
        session, member.workspace.id, member.user.id, "member.added",
        f"{member.user.name} added {invitee.name} as {payload.role}",
    )
    session.commit()
    hub.publish(
        member.workspace.id, "members.changed",
        {"user_id": invitee.id, "name": invitee.name, "role": payload.role},
    )
    return {"status": "added", "user_id": invitee.id, "role": payload.role}


@router.patch("/{workspace_id}/members/{user_id}")
def change_role(
    user_id: str,
    payload: RoleChange,
    member: Member = Depends(require_admin),
    session: Session = Depends(get_session),
):
    """Change a collaborator's role, within the limits of your own."""
    target = session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == member.workspace.id,
            WorkspaceMember.user_id == user_id,
        )
    )
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That person is not a member.")
    if target.role == "owner" and member.role != "owner":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the owner can change the owner's role."
        )
    if ROLE_RANK[payload.role] > ROLE_RANK[member.role]:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "You cannot grant a role above your own."
        )
    if target.user_id == member.workspace.owner_id and payload.role != "owner":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Transfer ownership before changing the owner's role.",
        )
    target.role = payload.role
    activity.record(
        session, member.workspace.id, member.user.id, "member.role_changed",
        f"{member.user.name} set a collaborator's role to {payload.role}",
        {"user_id": user_id, "role": payload.role},
    )
    session.commit()
    hub.publish(
        member.workspace.id, "members.changed", {"user_id": user_id, "role": payload.role}
    )
    return {"user_id": user_id, "role": payload.role}


@router.delete("/{workspace_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(
    user_id: str,
    session: Session = Depends(get_session),
    user: User = Depends(current_user),
    member: Member = Depends(workspace_member),
):
    """Remove a collaborator, or leave the workspace yourself."""
    leaving = user_id == user.id
    if not leaving:
        member.require("admin", "remove collaborators")
    if user_id == member.workspace.owner_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "The workspace owner cannot be removed."
        )
    target = session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == member.workspace.id,
            WorkspaceMember.user_id == user_id,
        )
    )
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That person is not a member.")
    session.delete(target)
    activity.record(
        session, member.workspace.id, user.id,
        "member.left" if leaving else "member.removed",
        f"{user.name} left the workspace" if leaving
        else f"{user.name} removed a collaborator",
        {"user_id": user_id},
    )
    session.commit()
    hub.publish(
        member.workspace.id, "members.changed", {"user_id": user_id, "role": None}
    )


@router.get("/{workspace_id}/activity")
def workspace_activity(
    limit: int = 50,
    member: Member = Depends(workspace_member),
    session: Session = Depends(get_session),
):
    """The workspace's recent activity feed."""
    return activity.recent(session, member.workspace.id, limit)


@router.get("/{workspace_id}/presence")
def workspace_presence(member: Member = Depends(workspace_member)):
    """Who is connected right now and which file each person has open."""
    return hub.members(member.workspace.id)
