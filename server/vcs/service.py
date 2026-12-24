"""Version control over the workspace's working tree.

Commits are snapshots of every text file, stored as deduplicated blobs keyed by
the hash of their contents, so recording the same file twice costs nothing. A
branch is a name pointing at a commit. This is the model the schema already
describes; the functions here are what reads and writes it.

Nothing shells out to `git`: a workspace's tree is shared by several people
through CRDT documents, and a second writer in a `.git` directory would be one
more thing to keep in step. Commits are recorded from the same snapshot the
agent and the editors both see.
"""
import difflib

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from ..models import Blob, Branch, Commit, CommitFile, Workspace
from ..workspaces import store


def head_of(session: Session, workspace_id: str, branch: str) -> Commit | None:
    """The commit a branch currently points at."""
    row = session.scalar(
        select(Branch).where(
            Branch.workspace_id == workspace_id, Branch.name == branch
        )
    )
    if row is None or not row.head_commit_id:
        return None
    return session.get(Commit, row.head_commit_id)


def branch_names(session: Session, workspace_id: str) -> list[Branch]:
    """Every branch in a workspace, oldest first."""
    return list(
        session.scalars(
            select(Branch)
            .where(Branch.workspace_id == workspace_id)
            .order_by(Branch.created_at)
        ).all()
    )


def tree_of(session: Session, commit_id: str | None) -> dict[str, str]:
    """The path → content map a commit recorded."""
    if not commit_id:
        return {}
    rows = session.execute(
        select(CommitFile.path, Blob.content)
        .join(Blob, Blob.sha256 == CommitFile.blob_sha)
        .where(CommitFile.commit_id == commit_id)
    ).all()
    return {path: content for path, content in rows}


def status(session: Session, workspace_id: str, branch: str) -> dict:
    """Compare the working tree against the branch head."""
    head = head_of(session, workspace_id, branch)
    committed = tree_of(session, head.id if head else None)
    working = store.snapshot(workspace_id)
    added = sorted(set(working) - set(committed))
    deleted = sorted(set(committed) - set(working))
    modified = sorted(
        path for path in set(working) & set(committed)
        if working[path] != committed[path]
    )
    return {
        "branch": branch,
        "head": _commit_out(head) if head else None,
        "added": added,
        "modified": modified,
        "deleted": deleted,
        "clean": not (added or modified or deleted),
    }


def diff_working(
    session: Session, workspace_id: str, branch: str, path: str
) -> dict:
    """A unified diff of one path between the branch head and the working tree."""
    relative = store.normalise(path)
    head = head_of(session, workspace_id, branch)
    committed = tree_of(session, head.id if head else None)
    before = committed.get(relative, "")
    try:
        after = store.read_text(workspace_id, relative)
    except (OSError, store.WorkspacePathError):
        after = ""
    return {
        "path": relative,
        "diff": _unified(before, after, relative,
                         relative in committed, bool(after) or relative in committed),
        "before_exists": relative in committed,
    }


def create_commit(
    session: Session,
    *,
    workspace_id: str,
    branch: str,
    author_id: str,
    message: str,
    agent_session_id: str | None = None,
) -> dict:
    """Record the working tree as a new commit on a branch."""
    branch_row = session.scalar(
        select(Branch).where(
            Branch.workspace_id == workspace_id, Branch.name == branch
        )
    )
    if branch_row is None:
        raise LookupError(f"There is no branch called {branch}.")

    parent = session.get(Commit, branch_row.head_commit_id) if branch_row.head_commit_id else None
    committed = tree_of(session, parent.id if parent else None)
    working = store.snapshot(workspace_id)

    changes: list[tuple[str, str, str | None]] = []
    for path, content in sorted(working.items()):
        previous = committed.get(path)
        if previous == content:
            continue
        digest = _store_blob(session, content)
        changes.append((path, "added" if previous is None else "modified", digest))
    for path in sorted(set(committed) - set(working)):
        changes.append((path, "deleted", None))

    if not changes:
        raise ValueError("There is nothing to commit.")

    commit = Commit(
        workspace_id=workspace_id,
        branch=branch,
        parent_id=parent.id if parent else None,
        author_id=author_id,
        message=message,
        agent_session_id=agent_session_id,
    )
    session.add(commit)
    session.flush()

    # A commit records the whole tree, so a checkout never has to walk history.
    for path, content in sorted(working.items()):
        session.add(
            CommitFile(
                commit_id=commit.id,
                path=path,
                blob_sha=_store_blob(session, content),
                change=dict(
                    (item[0], item[1]) for item in changes
                ).get(path, "unchanged"),
            )
        )
    branch_row.head_commit_id = commit.id
    session.flush()
    return {
        **_commit_out(commit),
        "changes": [
            {"path": path, "change": change} for path, change, _ in changes
        ],
    }


def commit_log(
    session: Session, workspace_id: str, branch: str | None, limit: int
) -> list[dict]:
    """A branch's history, newest first."""
    query = select(Commit).where(Commit.workspace_id == workspace_id)
    if branch:
        query = query.where(Commit.branch == branch)
    rows = session.scalars(
        query.order_by(desc(Commit.created_at)).limit(limit)
    ).all()
    counts = dict(
        session.execute(
            select(CommitFile.commit_id, func.count())
            .where(CommitFile.commit_id.in_([row.id for row in rows]),
                   CommitFile.change != "unchanged")
            .group_by(CommitFile.commit_id)
        ).all()
    ) if rows else {}
    return [
        {**_commit_out(row), "changed_files": counts.get(row.id, 0)} for row in rows
    ]


def commit_detail(session: Session, workspace_id: str, commit_id: str) -> dict:
    """One commit with a unified diff against its parent."""
    commit = session.get(Commit, commit_id)
    if commit is None or commit.workspace_id != workspace_id:
        raise LookupError("That commit does not exist.")
    before = tree_of(session, commit.parent_id)
    after = tree_of(session, commit.id)
    files = []
    for path in sorted(set(before) | set(after)):
        if before.get(path) == after.get(path):
            continue
        files.append({
            "path": path,
            "change": (
                "added" if path not in before
                else "deleted" if path not in after
                else "modified"
            ),
            "diff": _unified(
                before.get(path, ""), after.get(path, ""), path,
                path in before, path in after,
            ),
        })
    return {**_commit_out(commit), "files": files}


def create_branch(
    session: Session, workspace_id: str, name: str, from_branch: str, user_id: str
) -> dict:
    """Start a branch at another branch's head."""
    name = name.strip()
    exists = session.scalar(
        select(Branch).where(Branch.workspace_id == workspace_id, Branch.name == name)
    )
    if exists is not None:
        raise FileExistsError(f"A branch called {name} already exists.")
    source = session.scalar(
        select(Branch).where(
            Branch.workspace_id == workspace_id, Branch.name == from_branch
        )
    )
    if source is None:
        raise LookupError(f"There is no branch called {from_branch}.")
    row = Branch(
        workspace_id=workspace_id,
        name=name,
        head_commit_id=source.head_commit_id,
        created_by=user_id,
    )
    session.add(row)
    session.flush()
    return _branch_out(session, row)


def checkout_files(
    session: Session, workspace_id: str, branch: str
) -> dict[str, str]:
    """The tree a branch's head holds, for writing into the working directory."""
    row = session.scalar(
        select(Branch).where(Branch.workspace_id == workspace_id, Branch.name == branch)
    )
    if row is None:
        raise LookupError(f"There is no branch called {branch}.")
    return tree_of(session, row.head_commit_id)


def set_default_branch(session: Session, workspace_id: str, branch: str) -> None:
    """Record which branch the workspace is currently on."""
    workspace = session.get(Workspace, workspace_id)
    if workspace is not None:
        workspace.default_branch = branch


def _store_blob(session: Session, content: str) -> str:
    """Save content once, addressed by its hash, and return that hash."""
    digest = store.sha256_text(content)
    if session.get(Blob, digest) is None:
        session.add(
            Blob(sha256=digest, content=content, size=len(content.encode("utf-8")))
        )
        session.flush()
    return digest


def _unified(
    before: str, after: str, path: str, before_exists: bool, after_exists: bool
) -> str:
    """One file's unified diff, in the same shape the agent's previews use."""
    text = "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}" if before_exists else "/dev/null",
            tofile=f"b/{path}" if after_exists else "/dev/null",
            lineterm="\n",
        )
    )
    return text or "(No content changes.)"


def _commit_out(commit: Commit) -> dict:
    """The commit shape the history panel renders."""
    return {
        "id": commit.id,
        "branch": commit.branch,
        "parent_id": commit.parent_id,
        "author_id": commit.author_id,
        "message": commit.message,
        "agent_session_id": commit.agent_session_id,
        "created_at": commit.created_at.isoformat(),
    }


def _branch_out(session: Session, row: Branch) -> dict:
    """One branch and the commit it points at."""
    head = session.get(Commit, row.head_commit_id) if row.head_commit_id else None
    return {
        "name": row.name,
        "head_commit_id": row.head_commit_id,
        "head_message": head.message if head else "",
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat(),
    }


branch_out = _branch_out
