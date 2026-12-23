"""Central allow/ask/deny policy for every RITZZ tool call."""
from pathlib import Path
import os
import re

from runtime import current_actor, project_root

# What each workspace role is allowed to make the agent do. RITZZ must never be
# a way around the permissions a member already has in the IDE, so the policy
# below is applied before the per-tool rules further down.
READ_ONLY_TOOLS = {
    "read_file", "list_file", "project_tree", "check_python_syntax",
    "check_dependencies", "list_file_changes", "list_task_progress",
    "visualize_knowledge_graph", "analyze_code_quality",
}
ROLE_RANK = {"viewer": 0, "editor": 1, "admin": 2, "owner": 3}

DENIED_COMMANDS = {
    "format", "diskpart", "reg", "regedit", "bcdedit", "shutdown",
    "restart-computer", "stop-computer", "cipher", "takeown", "icacls",
}
DENIED_PREFIXES = (
    "remove-item", "del ", "erase ", "rd ", "rmdir ", "rm ",
    "sudo ", "runas ", "git push", "git reset --hard", "git clean",
    "curl ", "wget ", "invoke-webrequest", "start-bitstransfer",
)

READ_ONLY_PREFIXES = (
    "dir", "ls", "pwd", "get-childitem", "get-location", "type ",
    "get-content ", "cat ", "more ", "where ", "where.exe ",
    "findstr ", "select-string ", "git status", "git diff",
    "git log", "git show", "git ls-files", "python --version",
    "py --version", "node --version", "npm --version",
    "pip --version", "pytest", "python -m pytest", "py -m pytest",
)

def _inside(path: str | Path) -> bool:
    """True when the resolved path is the workspace root or a descendant."""
    root = project_root()
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=False)
        return os.path.commonpath([str(root), str(resolved)]) == str(root)
    except (OSError, ValueError):
        return False


def _role_decision(name: str) -> tuple[str, str] | None:
    """Block anything the requesting member could not do in the IDE itself."""
    actor = current_actor()
    rank = ROLE_RANK.get(str(actor.get("role", "viewer")).lower(), 0)
    if rank >= ROLE_RANK["editor"] or name in READ_ONLY_TOOLS:
        return None
    return "deny", (
        f"{actor.get('name', 'This member')} has view-only access to this "
        "workspace, so RITZZ cannot change its files or run commands here."
    )

def command_decision(command: str) -> tuple[str, str]:
    """Decide whether a command can run, needs approval, or is blocked."""
    normalized = command.strip().lower()
    if not normalized:
        return "deny", "Empty command."
    # Conservative checks. Shell syntax is complex; commands with chaining,
    # redirection, or embedded command execution require explicit approval.
    first = re.split(r"\s+", normalized, maxsplit=1)[0]
    if first in DENIED_COMMANDS or any(normalized.startswith(p) for p in DENIED_PREFIXES):
        return "deny", "This command is blocked by RITZZ's command policy."
    if any(token in normalized for token in ("&&", "||", ";", "|", ">", "<", "$(", "`")):
        return "ask", "Compound or redirected commands require approval."
    if any(normalized == p or normalized.startswith(p) for p in READ_ONLY_PREFIXES):
        return "allow", "Recognized read-only or test command."
    if first in {"python", "py", "node", "npm", "npx", "pip", "git"}:
        return "ask", "This command can execute code or change the environment."
    return "ask", "Unknown commands require approval."

def check(name: str, args: dict) -> tuple[str, str | None]:
    """Return ('allow'|'ask'|'deny', reason)."""
    blocked = _role_decision(name)
    if blocked:
        return blocked
    if name == "run_command":
        return command_decision(str(args.get("command", "")))
    if name == "analyze_code_quality":
        return "ask", "Running static-analysis tools executes project code."
    if name == "rollback_file_change":
        return "ask", "Rolling back a file change requires human approval."
    if name in {
        "write_file", "generate_file", "update_file", "delete_file",
        "create_directory",
    }:
        path = args.get("path", "")
        if not path or not _inside(path):
            return "deny", (
                "Path must remain inside the workspace directory: "
                f"{project_root()}"
            )
        if name == "delete_file":
            return "ask", "Deleting a file requires human approval."
        if name == "update_file":
            return "ask", "Updating existing file contents requires human approval."
        return "ask", "Writing project files requires human approval."
    if name in {"install_dependencies", "run_tests"}:
        return "ask", "Running tests or installing dependencies executes code or changes the environment."
    return "allow", None


def __getattr__(name):
    """Keep the historical module-level PROJECT constant working."""
    if name == "PROJECT":
        return project_root()
    raise AttributeError(name)
