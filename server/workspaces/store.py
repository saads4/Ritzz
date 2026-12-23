"""The on-disk working tree for each workspace.

Every path that reaches the filesystem goes through `safe_path`, and every
write goes through `file_lock`, so a collaborator's save, a CRDT flush and an
approved RITZZ patch can never interleave halfway through one file.

File tree nodes are identified by their relative path. That matches what the
existing local-folder mode already does and means the tree is always read from
the real directory rather than from a table that could drift out of step.
"""
import hashlib
import os
import shutil
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from ..config import settings

# Folders a developer almost never wants in the explorer, plus RITZZ's own
# index directory, which lives inside the workspace it describes.
HIDDEN_DIRECTORIES = {
    ".ritzz", ".forge", ".git", "node_modules", "__pycache__", ".venv", "venv",
    ".next", ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build",
}
TEXT_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".md", ".txt", ".html", ".htm",
    ".css", ".scss", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".sql", ".sh",
    ".ps1", ".c", ".h", ".cpp", ".cc", ".hpp", ".java", ".go", ".rs", ".rb",
    ".php", ".xml", ".svg", ".env", ".gitignore", ".dockerfile", "",
}
MAX_TEXT_BYTES = 2 * 1024 * 1024

_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
_locks_guard = threading.Lock()


class WorkspacePathError(ValueError):
    """Raised when a path would escape its workspace or is otherwise unusable."""


def workspace_root(workspace_id: str, create: bool = True) -> Path:
    """The directory holding one workspace's working tree."""
    root = settings.workspace_path(workspace_id)
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def file_lock(workspace_id: str, path: str) -> threading.Lock:
    """One lock per file, shared by editors, flushes and agent writes."""
    key = f"{workspace_id}:{normalise(path)}"
    with _locks_guard:
        return _locks[key]


def normalise(path: str) -> str:
    """Turn any incoming path into a clean workspace-relative POSIX path."""
    cleaned = str(path or "").replace("\\", "/").strip().strip("/")
    if not cleaned or cleaned == ".":
        return ""
    parts: list[str] = []
    for part in PurePosixPath(cleaned).parts:
        if part in {".", ""}:
            continue
        if part == "..":
            raise WorkspacePathError("Paths cannot step outside the workspace.")
        if part in {"/", "\\"} or ":" in part:
            raise WorkspacePathError(f"Unsupported path segment: {part!r}")
        parts.append(part)
    return "/".join(parts)


def safe_path(workspace_id: str, path: str) -> Path:
    """Resolve a workspace-relative path, refusing anything outside the root."""
    root = workspace_root(workspace_id)
    relative = normalise(path)
    target = (root / relative).resolve() if relative else root.resolve()
    try:
        inside = os.path.commonpath([str(root.resolve()), str(target)]) == str(root.resolve())
    except ValueError:
        inside = False
    if not inside:
        raise WorkspacePathError("That path is outside the workspace.")
    return target


def sha256_text(content: str) -> str:
    """Content hash used for change detection and for VCS blobs."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def is_probably_text(path: str) -> bool:
    """Whether a path is one the editor should try to open as text."""
    suffix = PurePosixPath(path).suffix.lower()
    return suffix in TEXT_SUFFIXES


def read_text(workspace_id: str, path: str) -> str:
    """Read one file, keeping its original line endings."""
    target = safe_path(workspace_id, path)
    if not target.is_file():
        raise FileNotFoundError(path)
    if target.stat().st_size > MAX_TEXT_BYTES:
        raise WorkspacePathError("That file is too large to open in the editor.")
    with target.open("r", encoding="utf-8", newline="", errors="replace") as handle:
        return handle.read()


def write_text(workspace_id: str, path: str, content: str) -> str:
    """Write a file atomically and return the new content hash."""
    target = safe_path(workspace_id, path)
    if not normalise(path):
        raise WorkspacePathError("A file path is required.")
    with file_lock(workspace_id, path):
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.ritzz-tmp")
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.replace(temporary, target)
    return sha256_text(content)


def create_entry(workspace_id: str, path: str, kind: str) -> str:
    """Create an empty file or a folder, refusing to clobber what is there."""
    relative = normalise(path)
    if not relative:
        raise WorkspacePathError("A name is required.")
    target = safe_path(workspace_id, relative)
    if target.exists():
        raise FileExistsError(relative)
    if kind == "folder":
        target.mkdir(parents=True, exist_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    return relative


def rename_entry(workspace_id: str, path: str, new_path: str) -> str:
    """Move a file or folder inside the workspace."""
    source = safe_path(workspace_id, path)
    destination = safe_path(workspace_id, new_path)
    if not source.exists():
        raise FileNotFoundError(path)
    if destination.exists():
        raise FileExistsError(new_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, destination)
    return normalise(new_path)


def delete_entry(workspace_id: str, path: str) -> list[str]:
    """Delete a file or folder and report every path that disappeared."""
    target = safe_path(workspace_id, path)
    relative = normalise(path)
    if not relative:
        raise WorkspacePathError("The workspace root cannot be deleted.")
    if not target.exists():
        raise FileNotFoundError(path)
    removed = [relative]
    if target.is_dir():
        removed = [item["path"] for item in walk_files(workspace_id, relative)] or []
        removed.append(relative)
        shutil.rmtree(target)
    else:
        target.unlink()
    return removed


def walk_files(workspace_id: str, subdirectory: str = "") -> list[dict]:
    """Every readable file under a path, as flat `{path, size}` records."""
    root = safe_path(workspace_id, subdirectory)
    base = workspace_root(workspace_id)
    results: list[dict] = []
    if not root.exists():
        return results
    for current, directories, filenames in os.walk(root):
        directories[:] = sorted(name for name in directories if name not in HIDDEN_DIRECTORIES)
        for filename in sorted(filenames):
            full = Path(current) / filename
            if filename.startswith(".") and filename.endswith(".ritzz-tmp"):
                continue
            try:
                relative = full.relative_to(base).as_posix()
            except ValueError:
                continue
            results.append({"path": relative, "size": full.stat().st_size})
    return results


def build_tree(workspace_id: str) -> list[dict]:
    """The nested file tree the explorer renders, sorted folders-first."""
    base = workspace_root(workspace_id)
    root: list[dict] = []
    index: dict[str, dict] = {}

    def folder_for(relative: str) -> list[dict]:
        """Return (creating if needed) the children list for a folder path."""
        if not relative:
            return root
        node = index.get(relative)
        if node is None:
            parent = folder_for(str(PurePosixPath(relative).parent).strip("."))
            node = {
                "id": relative,
                "name": PurePosixPath(relative).name,
                "type": "folder",
                "children": [],
            }
            index[relative] = node
            parent.append(node)
        return node["children"]

    for current, directories, filenames in os.walk(base):
        directories[:] = sorted(name for name in directories if name not in HIDDEN_DIRECTORIES)
        relative_dir = Path(current).relative_to(base).as_posix()
        relative_dir = "" if relative_dir == "." else relative_dir
        for name in directories:
            folder_for(f"{relative_dir}/{name}".strip("/"))
        children = folder_for(relative_dir)
        for name in sorted(filenames):
            if name.startswith(".") and name.endswith(".ritzz-tmp"):
                continue
            relative = f"{relative_dir}/{name}".strip("/")
            children.append({"id": relative, "name": name, "type": "file"})

    def sort_nodes(nodes: list[dict]) -> None:
        """Folders before files, then case-insensitive by name."""
        nodes.sort(key=lambda node: (node["type"] != "folder", node["name"].lower()))
        for node in nodes:
            if node.get("children"):
                sort_nodes(node["children"])

    sort_nodes(root)
    return root


def snapshot(workspace_id: str) -> dict[str, str]:
    """Read every text file in the workspace, for commits and merges."""
    contents: dict[str, str] = {}
    for record in walk_files(workspace_id):
        path = record["path"]
        if not is_probably_text(path) or record["size"] > MAX_TEXT_BYTES:
            continue
        try:
            contents[path] = read_text(workspace_id, path)
        except (OSError, WorkspacePathError):
            continue
    return contents


def remove_workspace(workspace_id: str) -> None:
    """Delete a workspace's working tree from disk."""
    root = settings.workspace_path(workspace_id)
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)


def touch_metadata(session, workspace_id: str, path: str, content: str, actor_id: str | None):
    """Record who last changed a file so the UI can attribute it."""
    from ..models import WorkspaceFile  # local import keeps this module importable alone

    relative = normalise(path)
    record = session.query(WorkspaceFile).filter_by(
        workspace_id=workspace_id, path=relative
    ).one_or_none()
    digest = sha256_text(content)
    if record is None:
        record = WorkspaceFile(workspace_id=workspace_id, path=relative, type="file")
        session.add(record)
    record.size = len(content.encode("utf-8"))
    record.content_sha256 = digest
    record.updated_by = actor_id
    record.deleted_at = None
    record.updated_at = datetime.now(timezone.utc)
    return record
