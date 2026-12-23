"""Per-workspace execution context and pluggable IO for the RITZZ harness.

The harness started life as a single-workspace CLI, so it read its project root
from ``Path.cwd()`` and talked to the operator through ``print``/``input``.
Running inside the collaborative IDE means several workspaces and several users
share one process, so both of those have to become per-run settings instead of
process-wide ones.

Everything here is a ``contextvars`` lookup with a CLI-shaped default: run the
harness from a terminal and it behaves exactly as it always did, bind a context
around it and the same code serves one workspace of one signed-in user.
"""
import contextvars
import json
import os
from contextlib import contextmanager
from pathlib import Path

# Legacy on-disk layout. New workspaces use `.ritzz`, but a workspace that was
# indexed back when the product was called Forge keeps its existing folder so
# nobody loses a Chroma index or a saved task run to a rename.
DATA_DIR_NAME = ".ritzz"
LEGACY_DATA_DIR_NAME = ".forge"

_workspace_root = contextvars.ContextVar("ritzz_workspace_root", default=None)
_emitter = contextvars.ContextVar("ritzz_emitter", default=None)
_approver = contextvars.ContextVar("ritzz_approver", default=None)
_actor = contextvars.ContextVar("ritzz_actor", default=None)


def project_root() -> Path:
    """The workspace the current run may touch; the process CWD when unbound."""
    root = _workspace_root.get()
    return Path(root) if root is not None else Path.cwd().resolve()


def set_workspace(root):
    """Point the current context at one workspace and return an undo token."""
    return _workspace_root.set(Path(root).resolve())


def reset_workspace(token) -> None:
    """Undo a previous :func:`set_workspace` call."""
    _workspace_root.reset(token)


def data_dir(root=None) -> Path:
    """Where RITZZ keeps a workspace's index, graph, and fallback state."""
    base = Path(root) if root is not None else project_root()
    legacy = base / LEGACY_DATA_DIR_NAME
    if legacy.is_dir():
        return legacy
    return base / DATA_DIR_NAME


def setting(name: str, default=None):
    """Read a RITZZ_* setting, still accepting its older FORGE_* spelling."""
    return os.getenv(f"RITZZ_{name}", os.getenv(f"FORGE_{name}", default))


def current_actor() -> dict:
    """Who asked for this run — a signed-in member, or the local CLI operator."""
    return _actor.get() or {"id": "local", "name": "local operator", "role": "owner"}


def emit(kind: str, message: str = "", **data) -> None:
    """Report progress to whoever is driving this run."""
    handler = _emitter.get()
    if handler is None:
        _print_event(kind, message, data)
        return
    handler({"kind": kind, "message": message, **data})


def _print_event(kind: str, message: str, data: dict) -> None:
    """Fall back to the harness's original console output."""
    label = kind.upper().replace("_", " ")
    text = message or json.dumps(data, ensure_ascii=False, default=str)
    print(f"[{label}] {text}" if text else f"[{label}]")


def request_approval(name: str, arguments: dict, reason: str, preview=None) -> bool:
    """Ask a human before an operation that changes files or runs code."""
    handler = _approver.get()
    if handler is not None:
        return bool(handler({
            "tool": name,
            "arguments": arguments,
            "reason": reason,
            "preview": preview,
        }))
    shown = {"path": arguments.get("path")} if "path" in arguments else arguments
    print(f"\n[APPROVAL REQUIRED] {name}({json.dumps(shown, ensure_ascii=False)})")
    print("Reason:", reason)
    try:
        answer = input("Allow this operation? [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in {"y", "yes"}


@contextmanager
def bind(root=None, emitter=None, approver=None, actor=None):
    """Run a block against one workspace with its own IO and identity."""
    tokens = []
    if root is not None:
        tokens.append((_workspace_root, _workspace_root.set(Path(root).resolve())))
    if emitter is not None:
        tokens.append((_emitter, _emitter.set(emitter)))
    if approver is not None:
        tokens.append((_approver, _approver.set(approver)))
    if actor is not None:
        tokens.append((_actor, _actor.set(actor)))
    try:
        yield project_root()
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)
