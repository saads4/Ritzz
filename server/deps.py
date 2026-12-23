"""Shared FastAPI dependencies: who is calling, and what they may do."""
from dataclasses import dataclass

from fastapi import Cookie, Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import get_session
from .models import ROLE_RANK, User, Workspace, WorkspaceMember
from .security import read_token


@dataclass(frozen=True)
class Member:
    """A signed-in user together with their role in one workspace."""

    user: User
    workspace: Workspace
    role: str

    def can(self, minimum: str) -> bool:
        """True when this role is at least as privileged as `minimum`."""
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK.get(minimum, 99)

    def require(self, minimum: str, action: str = "do that") -> None:
        """Stop the request unless the member is privileged enough."""
        if not self.can(minimum):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"Your {self.role} role in this workspace cannot {action}.",
            )

    def as_actor(self) -> dict:
        """The identity handed to the harness so its policy sees this role."""
        return {
            "id": self.user.id,
            "name": self.user.name,
            "email": self.user.email,
            "role": self.role,
        }


def _token_from(cookie: str | None, authorization: str | None) -> str | None:
    """Accept the session cookie, or a bearer token for scripts and tests."""
    if cookie:
        return cookie
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    return None


def current_user(
    session: Session = Depends(get_session),
    ritzz_session: str | None = Cookie(default=None, alias=settings.session_cookie),
    authorization: str | None = Header(default=None),
) -> User:
    """The signed-in user, or a 401."""
    token = _token_from(ritzz_session, authorization)
    user_id = read_token(token) if token else None
    user = session.get(User, user_id) if user_id else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in to continue.")
    return user


def resolve_member(session: Session, workspace_id: str, user: User) -> Member:
    """Look up a user's access to a workspace, or refuse the request."""
    workspace = session.get(Workspace, workspace_id)
    if workspace is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That workspace does not exist.")
    membership = session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user.id,
        )
    )
    if membership is None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "You are not a member of this workspace."
        )
    return Member(user=user, workspace=workspace, role=membership.role)


def workspace_member(
    workspace_id: str,
    session: Session = Depends(get_session),
    user: User = Depends(current_user),
) -> Member:
    """Path-parameter dependency for any workspace-scoped endpoint."""
    return resolve_member(session, workspace_id, user)


def require_editor(member: Member = Depends(workspace_member)) -> Member:
    """Guard for endpoints that change workspace content."""
    member.require("editor", "change this workspace")
    return member


def require_admin(member: Member = Depends(workspace_member)) -> Member:
    """Guard for endpoints that change membership or workspace settings."""
    member.require("admin", "manage this workspace")
    return member
