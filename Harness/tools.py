import ast
import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from commandlinesandbox import run as run_command
from permission import check as permission_check
from runtime import emit, project_root, request_approval

def _safe_path(path: str) -> Path:
    """Resolve a path and keep it inside the active workspace."""
    root = project_root()
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve(strict=False)
    try:
        if os.path.commonpath([str(root), str(resolved)]) != str(root):
            raise ValueError("Path is outside the workspace directory.")
    except ValueError:
        raise ValueError("Path is outside the workspace directory.")
    return resolved

def _relative(target: Path) -> str:
    """Show a workspace-relative path in messages instead of a server path."""
    try:
        return target.relative_to(project_root()).as_posix()
    except ValueError:
        return target.name

def read_file(path: str) -> str:
    """Read and return the contents of a project file."""
    target = _safe_path(path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")
    return target.read_text(encoding="utf-8")

def list_file(path: str = ".") -> list:
    """List the files and folders directly inside a project directory."""
    target = _safe_path(path)
    if not target.is_dir():
        raise NotADirectoryError(str(target))
    return sorted(
        [{"name": item.name, "type": "directory" if item.is_dir() else "file"}
         for item in target.iterdir()],
        key=lambda item: (item["type"] != "directory", item["name"].lower())
    )

def _content_hash(content: str) -> str:
    """Return a stable hash for checking that an approved file did not change."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()

def _read_exact(target: Path) -> str:
    """Read text without normalizing Windows line endings."""
    with target.open("r", encoding="utf-8", newline="") as source:
        return source.read()

def _normalise_newlines(content: str) -> str:
    """Give exact-text edits a consistent newline form while matching source."""
    return content.replace("\r\n", "\n").replace("\r", "\n")

def _restore_newlines(content: str, original: str) -> str:
    """Keep the original file's newline convention after a small text edit."""
    newline = "\r\n" if "\r\n" in original else "\r" if "\r" in original else "\n"
    return _normalise_newlines(content).replace("\n", newline)

def _check_expected(target: Path, expected_sha256: str | None):
    """Reject writes when the file no longer matches the reviewed version."""
    if expected_sha256 is None:
        return
    exists = target.is_file()
    if expected_sha256 == "__missing__":
        if exists:
            raise RuntimeError(f"File appeared after review; refusing to overwrite: {target}")
        return
    if not exists or _content_hash(_read_exact(target)) != expected_sha256:
        raise RuntimeError(f"File changed after review; refusing to overwrite: {target}")

def _atomic_write(target: Path, content: str, expected_sha256: str | None = None) -> str:
    """Write file changes through a temporary file so writes replace safely."""
    target.parent.mkdir(parents=True, exist_ok=True)
    _check_expected(target, expected_sha256)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=target.parent, delete=False,
        newline=""
    ) as temp:
        temp.write(content)
        temp_path = Path(temp.name)
    try:
        _check_expected(target, expected_sha256)
        os.replace(temp_path, target)
    except (OSError, RuntimeError):
        if temp_path.exists():
            temp_path.unlink()
        raise
    return f"Successfully wrote {_relative(target)}"

def write_file(path: str, content: str, _expected_sha256: str | None = None) -> str:
    """Create or replace a project file."""
    return _atomic_write(_safe_path(path), content, _expected_sha256)

def generate_file(path: str, content: str, _expected_sha256: str | None = None) -> str:
    """Create a new project file and fail if it already exists."""
    target = _safe_path(path)
    if target.exists() and _expected_sha256 != "__missing__":
        raise FileExistsError(f"{target} already exists; use update_file or write_file.")
    return _atomic_write(target, content, _expected_sha256)

def update_file(
    path: str,
    old_text: str,
    new_text: str,
    replace_all: bool = False,
    _expected_sha256: str | None = None,
) -> str:
    """Replace matching text in a file, once or throughout the file."""
    target = _safe_path(path)
    if not target.is_file():
        raise FileNotFoundError(str(target))
    original = _read_exact(target)
    content = _normalise_newlines(original)
    _check_expected(target, _expected_sha256)
    old_text = _normalise_newlines(old_text)
    new_text = _normalise_newlines(new_text)
    count = content.count(old_text)
    if not old_text or count == 0:
        raise ValueError("The exact old_text was not found.")
    if count > 1 and not replace_all:
        raise ValueError(f"old_text occurs {count} times; provide a unique block or set replace_all=true.")
    updated = content.replace(old_text, new_text) if replace_all else content.replace(old_text, new_text, 1)
    updated = _restore_newlines(updated, original)
    return _atomic_write(target, updated, _expected_sha256)

def preview_file_patch(name: str, arguments: dict) -> dict:
    """Build the exact unified diff and version guard for an approved file write."""
    path = arguments.get("path", "")
    if not isinstance(path, str) or not path:
        raise ValueError("A project file path is required.")
    target = _safe_path(path)
    path = _relative(target)
    if target.exists() and not target.is_file():
        raise IsADirectoryError(str(target))
    before_exists = target.is_file()
    if name == "generate_file" and before_exists:
        raise FileExistsError(f"{target} already exists; use update_file or write_file.")
    if name == "delete_file" and not before_exists:
        raise FileNotFoundError(str(target))
    if name == "update_file" and not before_exists:
        raise FileNotFoundError(str(target))
    before = _read_exact(target) if before_exists else ""
    if name == "update_file":
        if not isinstance(arguments.get("old_text"), str) or not isinstance(
            arguments.get("new_text"), str
        ):
            raise ValueError("File updates require string old_text and new_text values.")
        logical_before = _normalise_newlines(before)
        old_text = _normalise_newlines(arguments.get("old_text", ""))
        new_text = _normalise_newlines(arguments.get("new_text", ""))
        count = logical_before.count(old_text)
        if not old_text or count == 0:
            raise ValueError("The exact old_text was not found.")
        if count > 1 and not arguments.get("replace_all", False):
            raise ValueError(f"old_text occurs {count} times; provide a unique block.")
        updated = (
            logical_before.replace(old_text, new_text)
            if arguments.get("replace_all")
            else logical_before.replace(old_text, new_text, 1)
        )
        after = _restore_newlines(updated, before)
    elif name == "delete_file":
        after = ""
    else:
        after = arguments.get("content", "")
        if not isinstance(after, str):
            raise ValueError("File content must be a string.")
    from_name = f"a/{path}" if before_exists else "/dev/null"
    to_name = "/dev/null" if name == "delete_file" else f"b/{path}"
    diff = "".join(difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=from_name,
        tofile=to_name,
        lineterm="\n",
    ))
    return {
        "path": path,
        "before_exists": before_exists,
        "before_text": before,
        "after_exists": name != "delete_file",
        "after_text": after,
        "before_sha256": _content_hash(before) if before_exists else "__missing__",
        "after_sha256": _content_hash(after),
        "diff": diff or "(No content changes.)",
        "changed": before != after or not before_exists,
    }

def preview_rollback(change_id: str, history_store) -> dict:
    """Prepare a rollback diff without changing the current file."""
    patch = history_store.get_patch(change_id) if history_store else None
    if not patch or patch.get("status") != "applied":
        raise ValueError(f"No applied patch exists with ID {change_id}.")
    target = _safe_path(patch["path"])
    before_exists = patch.get("after_exists", True)
    if before_exists and not target.is_file():
        raise FileNotFoundError(f"Cannot roll back a missing file: {target}")
    if not before_exists and target.exists():
        raise RuntimeError("File appeared after the patch; refusing to overwrite it during rollback.")
    before = _read_exact(target) if before_exists else ""
    expected = patch["after_sha256"] if before_exists else "__missing__"
    if before_exists and _content_hash(before) != expected:
        raise RuntimeError("File changed after the patch; refusing to overwrite it during rollback.")
    after = patch["before_text"] if patch["before_exists"] else ""
    diff = "".join(difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a/{patch['path']}" if before_exists else "/dev/null",
        tofile=f"b/{patch['path']}" if patch["before_exists"] else "/dev/null",
        lineterm="\n",
    ))
    return {
        "path": patch["path"],
        "before_exists": before_exists,
        "before_text": before,
        "after_exists": patch["before_exists"],
        "after_text": after,
        "before_sha256": expected,
        "after_sha256": patch["before_sha256"],
        "diff": diff or "(No content changes.)",
        "changed": True,
        "rollback_of": change_id,
    }

def rollback_file_change(change_id: str, history_store=None) -> dict:
    """Restore one approved patch only when the file still matches its result."""
    preview = preview_rollback(change_id, history_store)
    target = _safe_path(preview["path"])
    if preview["after_exists"]:
        _atomic_write(target, preview["after_text"], preview["before_sha256"])
        message = f"Restored the prior contents of {preview['path']}."
    else:
        _check_expected(target, preview["before_sha256"])
        if target.exists():
            target.unlink()
        message = f"Removed the file created by patch {change_id}."
    return {**preview, "message": message}

def delete_file(path: str, _expected_sha256: str | None = None) -> str:
    """Delete a file inside the project."""
    target = _safe_path(path)
    if not target.is_file():
        raise FileNotFoundError(str(target))
    _check_expected(target, _expected_sha256)
    target.unlink()
    return f"Deleted {_relative(target)}"

def create_directory(path: str) -> str:
    """Create a project directory and any missing parent folders."""
    target = _safe_path(path)
    target.mkdir(parents=True, exist_ok=True)
    return f"Created directory {_relative(target) or '.'}"

def project_tree(path: str = ".", max_depth: int = 3) -> str:
    """Build a compact text view of the project folder structure."""
    root = _safe_path(path)
    lines = []
    for current, dirs, names in os.walk(root):
        current_path = Path(current)
        depth = len(current_path.relative_to(root).parts)
        dirs[:] = sorted(d for d in dirs if d not in {".git", "__pycache__", "node_modules", ".venv", "venv"})
        if depth >= max_depth:
            dirs[:] = []
        prefix = "  " * depth
        for directory in dirs:
            lines.append(f"{prefix}[D] {directory}")
        for filename in sorted(names):
            lines.append(f"{prefix}[F] {filename}")
    return "\n".join(lines[:500])

def check_python_syntax(path: str) -> dict:
    """Check whether a Python file has valid syntax."""
    target = _safe_path(path)
    source = target.read_text(encoding="utf-8")
    try:
        ast.parse(source, filename=str(target))
        return {"ok": True, "message": "Python syntax is valid."}
    except SyntaxError as exc:
        return {"ok": False, "message": f"Line {exc.lineno}: {exc.msg}"}

def check_dependencies(path: str = ".") -> dict:
    """Find Python and Node dependencies declared in the project."""
    root = _safe_path(path)
    requirements = root / "requirements.txt"
    package_json = root / "package.json"
    result = {"python_requirements": [], "node_dependencies": [], "notes": []}
    if requirements.exists():
        for line in requirements.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                result["python_requirements"].append(line)
    if package_json.exists():
        try:
            package = json.loads(package_json.read_text(encoding="utf-8"))
            result["node_dependencies"] = sorted(set(
                list(package.get("dependencies", {}).keys()) +
                list(package.get("devDependencies", {}).keys())
            ))
        except json.JSONDecodeError as exc:
            result["notes"].append(f"Invalid package.json: {exc}")
    if not requirements.exists() and not package_json.exists():
        result["notes"].append("No requirements.txt or package.json found.")
    return result

def run_tests(command: str = "python -m pytest -q", timeout: int = 120) -> dict:
    """Run the project test command with a timeout."""
    return run_command(command, timeout=timeout)

def analyze_code_quality(timeout: int = 90) -> dict:
    """Run available static analyzers and return structured findings."""
    from quality import analyze_project
    return analyze_project(timeout=timeout)

def visualize_knowledge_graph(
    file_filter: str = "",
    node_type: str = "",
    relationship: str = "",
    changed_files: list | None = None,
) -> dict:
    """Refresh and open the local interactive view of the indexed Python graph."""
    from codebase import CodebaseKnowledgeBase
    knowledge = CodebaseKnowledgeBase(project_root())
    try:
        return knowledge.write_visualization(
            file_filter=file_filter,
            node_type=node_type,
            relationship=relationship,
            highlight_files=changed_files or [],
            open_browser=True,
        )
    finally:
        knowledge.close()

def list_file_changes(limit: int = 20, history_store=None) -> list:
    """List recent accepted or rejected file patches and their rollback IDs."""
    if history_store:
        return history_store.list_patches(limit)
    from history import ProjectHistory
    store = ProjectHistory()
    try:
        return store.list_patches(limit)
    finally:
        store.close()

def list_task_progress(limit: int = 50, history_store=None) -> list:
    """Show persisted task IDs, dependencies, affected files, and progress."""
    if history_store:
        return history_store.list_tasks(limit)
    from history import ProjectHistory
    store = ProjectHistory()
    try:
        return store.list_tasks(limit)
    finally:
        store.close()

def install_dependencies(command: str) -> dict:
    """Run a dependency installation command with a longer timeout."""
    return run_command(command, timeout=300)

TOOL_MAP = {
    "read_file": read_file,
    "list_file": list_file,
    "write_file": write_file,
    "generate_file": generate_file,
    "update_file": update_file,
    "delete_file": delete_file,
    "create_directory": create_directory,
    "project_tree": project_tree,
    "check_python_syntax": check_python_syntax,
    "check_dependencies": check_dependencies,
    "run_tests": run_tests,
    "analyze_code_quality": analyze_code_quality,
    "rollback_file_change": rollback_file_change,
    "list_file_changes": list_file_changes,
    "list_task_progress": list_task_progress,
    "visualize_knowledge_graph": visualize_knowledge_graph,
    "run_command": run_command,
    "install_dependencies": install_dependencies,
}

TOOL_SCHEMA = [
    {"type": "function", "function": {"name": "read_file", "description": "Read a project file.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "list_file", "description": "List files and folders in a project directory.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "project_tree", "description": "Show a compact project tree.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "max_depth": {"type": "integer"}}, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "write_file", "description": "Create or overwrite a project file.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "generate_file", "description": "Create a new project file; fails if it already exists.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "update_file", "description": "Replace an exact text block in a project file.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}, "replace_all": {"type": "boolean"}}, "required": ["path", "old_text", "new_text"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "delete_file", "description": "Delete a project file. Requires approval.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "create_directory", "description": "Create a project directory.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "check_python_syntax", "description": "Parse a Python file and report syntax errors.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "check_dependencies", "description": "Inspect requirements.txt and package.json without installing anything.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "run_tests", "description": "Run the project's tests using the provided command.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}, "timeout": {"type": "integer"}}, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "analyze_code_quality", "description": "Run Ruff, Pylint, Mypy, Bandit, and Radon when installed; return structured findings.", "parameters": {"type": "object", "properties": {"timeout": {"type": "integer"}}, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "rollback_file_change", "description": "Restore a file from an earlier approved patch. Requires approval.", "parameters": {"type": "object", "properties": {"change_id": {"type": "string"}}, "required": ["change_id"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "list_file_changes", "description": "List recent approved, rejected, and rolled-back file changes.", "parameters": {"type": "object", "properties": {"limit": {"type": "integer"}}, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "list_task_progress", "description": "List persisted Forge task IDs, dependencies, files, status, and retry counts.", "parameters": {"type": "object", "properties": {"limit": {"type": "integer"}}, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "visualize_knowledge_graph", "description": "Refresh and open the interactive AST knowledge graph in a local browser.", "parameters": {"type": "object", "properties": {"file_filter": {"type": "string"}, "node_type": {"type": "string"}, "relationship": {"type": "string"}, "changed_files": {"type": "array", "items": {"type": "string"}}}, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "run_command", "description": "Run a PowerShell command in the project directory. Approval may be required.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}, "timeout": {"type": "integer"}}, "required": ["command"], "additionalProperties": False}}},
]

_INTERNAL_ARGUMENTS = {"_expected_sha256", "session_id", "source", "history_store"}


def _schema_for(tool_name: str) -> dict:
    """The declared parameters for one tool, or an empty schema if untyped."""
    for entry in TOOL_SCHEMA:
        function = entry.get("function", {})
        if function.get("name") == tool_name:
            return function.get("parameters", {}) or {}
    return {}


def check_arguments(tool_name: str, arguments: dict) -> str:
    """Report what is wrong with a tool call, as advice the model can act on.

    Calling a tool with a key it does not take raises TypeError, which reaches
    the model as a bare Python error it cannot learn anything from. Naming the
    accepted parameters instead lets it correct the call and try again.
    """
    schema = _schema_for(tool_name)
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return ""
    allowed = set(properties)
    unexpected = [
        key for key in arguments
        if key not in allowed and key not in _INTERNAL_ARGUMENTS
    ]
    missing = [key for key in schema.get("required", []) if key not in arguments]
    problems = []
    if unexpected:
        problems.append(
            f"does not take {', '.join(sorted(unexpected))}"
        )
    if missing:
        problems.append(f"requires {', '.join(missing)}")
    if not problems:
        return ""
    accepted = ", ".join(sorted(allowed)) or "no arguments"
    return (
        f"{tool_name} {' and '.join(problems)}. "
        f"It accepts: {accepted}. Call it again with the correct arguments."
    )


def execute_tool(
    tool_name: str, arguments: dict, approved: bool = False, history_store=None
):
    """Check permission, run a named tool, and return a consistent result."""
    if tool_name not in TOOL_MAP:
        return {"ok": False, "error": f"Unknown tool: {tool_name}"}
    complaint = check_arguments(tool_name, arguments)
    if complaint:
        return {"ok": False, "error": complaint, "invalid_arguments": True}
    action, reason = permission_check(tool_name, arguments)
    if action == "deny":
        return {"ok": False, "blocked": True, "error": reason}
    if action == "ask" and not approved:
        return {"ok": False, "needs_approval": True, "reason": reason}
    try:
        if tool_name in {"rollback_file_change", "list_file_changes", "list_task_progress"}:
            result = TOOL_MAP[tool_name](**arguments, history_store=history_store)
        else:
            result = TOOL_MAP[tool_name](**arguments)
        if isinstance(result, dict) and "returncode" in result:
            return {"ok": result["returncode"] == 0, **result}
        return {"ok": True, "result": result}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def __getattr__(name):
    """Keep the historical module-level PROJECT constant working."""
    if name == "PROJECT":
        return project_root()
    raise AttributeError(name)
