"""Request and response shapes for the RITZZ API."""
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator

from .models import ROLES


class SignupRequest(BaseModel):
    """Create an account."""

    email: EmailStr
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=200)


class LoginRequest(BaseModel):
    """Sign in with an existing account."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class UserOut(BaseModel):
    """A person as the UI shows them."""

    id: str
    email: str
    name: str
    avatar_color: str


class WorkspaceCreate(BaseModel):
    """Start a new shared project."""

    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=2000)
    template: str = Field(default="starter", max_length=40)


class WorkspaceUpdate(BaseModel):
    """Change workspace settings."""

    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=2000)


class WorkspaceOut(BaseModel):
    """A workspace plus the caller's own role in it."""

    id: str
    name: str
    description: str
    owner_id: str
    default_branch: str
    role: str
    member_count: int
    created_at: datetime
    updated_at: datetime


class MemberOut(BaseModel):
    """One collaborator in a workspace."""

    user_id: str
    name: str
    email: str
    avatar_color: str
    role: str
    joined_at: datetime


class MemberInvite(BaseModel):
    """Invite somebody by email, at a chosen role."""

    email: EmailStr
    role: str = "editor"

    @field_validator("role")
    @classmethod
    def known_role(cls, value: str) -> str:
        """Reject roles the permission model does not define."""
        if value not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        return value


class RoleChange(BaseModel):
    """Change an existing member's role."""

    role: str

    @field_validator("role")
    @classmethod
    def known_role(cls, value: str) -> str:
        """Reject roles the permission model does not define."""
        if value not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        return value


class FileWrite(BaseModel):
    """Save a file's full contents."""

    path: str = Field(min_length=1, max_length=1024)
    content: str = ""


class EntryCreate(BaseModel):
    """Create a file or folder."""

    path: str = Field(min_length=1, max_length=1024)
    type: str = "file"

    @field_validator("type")
    @classmethod
    def known_type(cls, value: str) -> str:
        """Only files and folders exist in the explorer."""
        if value not in {"file", "folder"}:
            raise ValueError("type must be 'file' or 'folder'")
        return value


class EntryRename(BaseModel):
    """Move or rename a path."""

    path: str = Field(min_length=1, max_length=1024)
    new_path: str = Field(min_length=1, max_length=1024)


class ChatSend(BaseModel):
    """Post a message in the workspace discussion."""

    body: str = Field(min_length=1, max_length=8000)


class CommentCreate(BaseModel):
    """Annotate a range of lines, or reply within a thread."""

    path: str = Field(min_length=1, max_length=1024)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    body: str = Field(min_length=1, max_length=8000)
    thread_root_id: str | None = None
    approval_id: str | None = None


class SessionCreate(BaseModel):
    """Open a RITZZ session, shared with the workspace or private."""

    title: str = Field(default="New session", max_length=200)
    visibility: str = "shared"

    @field_validator("visibility")
    @classmethod
    def known_visibility(cls, value: str) -> str:
        """Sessions are either shared with collaborators or private."""
        if value not in {"shared", "private"}:
            raise ValueError("visibility must be 'shared' or 'private'")
        return value


class AgentPrompt(BaseModel):
    """Ask RITZZ to do something in this workspace."""

    message: str = Field(min_length=1, max_length=20000)
    resume_task_id: str = Field(default="", max_length=64)


class ApprovalDecision(BaseModel):
    """Approve or reject a change RITZZ proposed."""

    approved: bool
    note: str = Field(default="", max_length=2000)


class CommitCreate(BaseModel):
    """Record the current working tree as a commit."""

    message: str = Field(min_length=1, max_length=2000)
    branch: str | None = None


class BranchCreate(BaseModel):
    """Start a new branch from the current head."""

    name: str = Field(min_length=1, max_length=120)
    from_branch: str | None = None


class MergeRequest(BaseModel):
    """Merge one branch into another."""

    source: str = Field(min_length=1, max_length=120)
    target: str | None = None
