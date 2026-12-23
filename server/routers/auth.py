"""Accounts and sessions."""
import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_session
from ..deps import current_user
from ..models import Invitation, User, WorkspaceMember
from ..schemas import LoginRequest, SignupRequest, UserOut
from ..security import create_token, hash_password, needs_rehash, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Readable, distinguishable cursor colours for presence.
PRESENCE_COLORS = (
    "#0a84ff", "#ff9f0a", "#30d158", "#bf5af2", "#ff375f",
    "#64d2ff", "#ffd60a", "#5e5ce6", "#ff6482", "#2dd4bf",
)


def _public(user: User) -> UserOut:
    """Only the fields the browser needs."""
    return UserOut(
        id=user.id, email=user.email, name=user.name, avatar_color=user.avatar_color
    )


def _set_cookie(response: Response, user_id: str) -> None:
    """Issue the session cookie for a signed-in user."""
    response.set_cookie(
        settings.session_cookie,
        create_token(user_id),
        max_age=settings.session_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=False,
        path="/",
    )


def _claim_invitations(session: Session, user: User) -> None:
    """Turn any invitations for this email into real memberships."""
    pending = session.scalars(
        select(Invitation).where(
            func.lower(Invitation.email) == user.email.lower(),
            Invitation.accepted_at.is_(None),
        )
    ).all()
    for invitation in pending:
        exists = session.scalar(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == invitation.workspace_id,
                WorkspaceMember.user_id == user.id,
            )
        )
        if exists is None:
            session.add(
                WorkspaceMember(
                    workspace_id=invitation.workspace_id,
                    user_id=user.id,
                    role=invitation.role,
                    invited_by=invitation.invited_by,
                )
            )
        invitation.accepted_at = datetime.now(timezone.utc)


@router.post("/signup", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def signup(payload: SignupRequest, response: Response, session: Session = Depends(get_session)):
    """Create an account and sign in straight away."""
    if not settings.allow_signup:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Sign-ups are closed on this server.")
    email = payload.email.lower().strip()
    if session.scalar(select(User).where(func.lower(User.email) == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "That email already has an account.")
    user = User(
        email=email,
        name=payload.name.strip(),
        password_hash=hash_password(payload.password),
        avatar_color=secrets.choice(PRESENCE_COLORS),
        last_seen_at=datetime.now(timezone.utc),
    )
    session.add(user)
    session.flush()
    _claim_invitations(session, user)
    session.commit()
    _set_cookie(response, user.id)
    return _public(user)


@router.post("/login", response_model=UserOut)
def login(payload: LoginRequest, response: Response, session: Session = Depends(get_session)):
    """Sign in with an email and password."""
    email = payload.email.lower().strip()
    user = session.scalar(select(User).where(func.lower(User.email) == email))
    if user is None or not verify_password(payload.password, user.password_hash):
        # Same message either way, so the response cannot confirm an address.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect email or password.")
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)
    user.last_seen_at = datetime.now(timezone.utc)
    _claim_invitations(session, user)
    session.commit()
    _set_cookie(response, user.id)
    return _public(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response):
    """Clear the session cookie."""
    response.delete_cookie(settings.session_cookie, path="/")


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)):
    """Who the current session belongs to."""
    return _public(user)
