"""Runs the RITZZ harness for one workspace and streams what it does.

The harness is a synchronous LangGraph program that reports progress through
`runtime.emit` and blocks on `runtime.request_approval`. The service is async.
This module is the one place those two worlds meet:

* a run executes on a worker thread, bound to the workspace's working tree with
  `runtime.bind`, so `project_root()`, the emitter, the approver and the actor
  are all that run's own;
* every event the harness emits is persisted as an `agent_messages` row and
  pushed to each subscriber's queue, which the SSE endpoint drains;
* an approval blocks the worker thread on a `threading.Event` while a row sits
  in `approval_requests` for a collaborator to decide over HTTP;
* before the agent reads anything, every open shared document is flushed to
  disk, and after it writes, the new bytes are merged back into those same
  documents — so the agent never works on stale text and never lands a change
  behind an editor's back.
"""
import asyncio
import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from ..config import settings
from ..db import SessionLocal
from ..harness_bridge import agents as harness_agents, harness_runtime
from ..models import AgentMessage, AgentSession, AgentTask, ApprovalRequest
from ..realtime.collab import documents
from ..realtime.hub import hub
from ..workspaces import store

log = logging.getLogger("ritzz.agent")

# Tools whose success changes a file, and therefore the shared document.
WRITE_TOOLS = {"write_file", "generate_file", "update_file", "create_directory"}
DELETE_TOOLS = {"delete_file"}

# What each graph node is called in the chat panel, and whether it is the
# agent thinking, acting, or reporting. The panel groups events by this.
NODE_EVENTS: dict[str, tuple[str, str]] = {
    "retrieve": ("context", "Retrieved project context"),
    "intent_router": ("reasoning", "Decided how to handle the request"),
    "planner": ("plan", "Created an implementation plan"),
    "generator": ("generate", "Generated file contents"),
    "verifier": ("verify", "Verified the generated code"),
    "debugger": ("debug", "Diagnosed a failure"),
    "tools": ("tools", "Ran tools"),
    "llm": ("reasoning", "Composed a reply"),
    "resume": ("reasoning", "Resumed a saved task"),
}


def _utcnow() -> datetime:
    """A timezone-aware stamp for rows this module writes."""
    return datetime.now(timezone.utc)


@dataclass
class AgentRun:
    """One in-flight turn of one session."""

    run_id: str
    session_id: str
    workspace_id: str
    actor: dict
    prompt: str
    started_at: datetime = field(default_factory=_utcnow)
    status: str = "running"
    # Approval id → the event the worker thread is parked on.
    waiters: dict[str, threading.Event] = field(default_factory=dict)
    decisions: dict[str, bool] = field(default_factory=dict)
    cancelled: threading.Event = field(default_factory=threading.Event)
    # How many entries of the run's growing tool_results list were reported.
    reported_results: int = 0
    sequence: int = 0

    def describe(self) -> dict:
        """What the API reports about this run."""
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "status": self.status,
            "started_at": self.started_at.isoformat(),
            "prompt": self.prompt,
            "actor": self.actor,
        }


class AgentRunner:
    """Owns every live agent run in this process."""

    def __init__(self) -> None:
        """Start with nothing running."""
        self._runs: dict[str, AgentRun] = {}
        self._by_approval: dict[str, AgentRun] = {}
        # Kept per session, not per run: a panel opens its stream before it
        # sends the message that starts the run it wants to watch.
        self._subscribers: dict[str, list[asyncio.Queue]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._guard = threading.Lock()

    # ---- lifecycle -------------------------------------------------------

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Remember the serving loop so the worker thread can publish into it."""
        self._loop = loop

    def active(self, session_id: str) -> AgentRun | None:
        """The run in progress for a session, if there is one."""
        run = self._runs.get(session_id)
        return run if run and run.status == "running" else None

    def get(self, session_id: str) -> AgentRun | None:
        """The most recent run for a session, finished or not."""
        return self._runs.get(session_id)

    def subscribe(self, session_id: str) -> asyncio.Queue:
        """A queue that receives every event of this session's runs."""
        queue: asyncio.Queue = asyncio.Queue()
        with self._guard:
            self._subscribers.setdefault(session_id, []).append(queue)
        run = self._runs.get(session_id)
        if run is not None and run.status != "running":
            queue.put_nowait({"kind": "run.finished", "status": run.status})
        return queue

    def unsubscribe(self, session_id: str, queue: asyncio.Queue) -> None:
        """Drop a closed SSE connection's queue."""
        with self._guard:
            queues = self._subscribers.get(session_id)
            if queues is None:
                return
            if queue in queues:
                queues.remove(queue)
            if not queues:
                self._subscribers.pop(session_id, None)

    async def start(
        self,
        *,
        session_id: str,
        workspace_id: str,
        actor: dict,
        prompt: str,
        resume_task_id: str = "",
    ) -> AgentRun:
        """Flush the shared documents, then begin one turn on a worker thread."""
        if self.active(session_id) is not None:
            raise RuntimeError("This session is already running a request.")
        self._loop = asyncio.get_running_loop()

        # The agent must read what people have actually typed, not the last
        # debounced save, so every open document is written out first.
        flushed = await documents.flush_workspace(workspace_id)

        run = AgentRun(
            run_id=uuid.uuid4().hex,
            session_id=session_id,
            workspace_id=workspace_id,
            actor=actor,
            prompt=prompt,
        )
        with self._guard:
            self._runs[session_id] = run

        self._set_session_status(session_id, "running", run.run_id)
        self._publish(
            run,
            {
                "kind": "run.started",
                "message": f"RITZZ is working on this request as {actor.get('name')}.",
                "run_id": run.run_id,
                "synced_files": flushed,
            },
            persist=True,
            role="system",
        )

        thread = threading.Thread(
            target=self._execute,
            args=(run, resume_task_id),
            name=f"ritzz-agent-{run.run_id[:8]}",
            daemon=True,
        )
        thread.start()
        return run

    def cancel(self, session_id: str) -> bool:
        """Ask a run to stop at its next approval point."""
        run = self.active(session_id)
        if run is None:
            return False
        run.cancelled.set()
        # Release anything already parked on a decision.
        for approval_id, waiter in list(run.waiters.items()):
            run.decisions[approval_id] = False
            waiter.set()
        return True

    # ---- the worker thread -----------------------------------------------

    def _execute(self, run: AgentRun, resume_task_id: str) -> None:
        """Run one turn of the LangGraph agent and stream everything it does."""
        root = settings.workspace_path(run.workspace_id)
        final_text = ""
        status = "failed"
        try:
            with harness_runtime.bind(
                root=root,
                emitter=lambda event: self._on_emit(run, event),
                approver=lambda request: self._on_approval(run, request),
                actor=run.actor,
            ):
                merged: dict[str, Any] = {}
                for node, update in harness_agents.stream_turn(
                    run.prompt, session_id=run.session_id,
                    resume_task_id=resume_task_id,
                ):
                    if node == "__end__":
                        merged = update if isinstance(update, dict) else merged
                        continue
                    if isinstance(update, dict):
                        merged.update(update)
                        self._on_node(run, node, update)
                    if run.cancelled.is_set():
                        break

            if run.cancelled.is_set():
                status = "cancelled"
                final_text = "The request was cancelled."
            else:
                final_text = harness_agents.final_message(merged)
                # Reasoning the model wrote into its reply belongs in the
                # thinking lane, not in the answer.
                leaked = harness_agents.final_reasoning(merged)
                if leaked:
                    self._publish(
                        run,
                        {"kind": "reasoning", "message": leaked},
                        persist=True,
                        role="assistant",
                    )
                status = harness_agents.run_status_for(merged)
                # A question with no plan has no tasks to be partway through,
                # so "in_progress" would only read as unfinished work.
                if status == "in_progress" and not merged.get("tasks"):
                    status = "completed"
                self._save_tasks(run, merged.get("tasks") or [])
                self._report_outcome(run, merged)
        except LookupError as exc:
            final_text = str(exc)
        except Exception as exc:  # the run must not take the service with it
            log.exception("Agent run %s failed", run.run_id)
            final_text = f"{type(exc).__name__}: {exc}"
            self._publish(
                run,
                {"kind": "error", "message": final_text},
                persist=True,
                role="system",
            )
        finally:
            run.status = status
            if final_text:
                self._publish(
                    run,
                    {"kind": "message", "message": final_text},
                    persist=True,
                    role="assistant",
                )
            session_status = (
                "idle" if status in {"completed", "in_progress"} else status
            )
            self._set_session_status(run.session_id, session_status, run.run_id)
            self._publish(
                run,
                {"kind": "run.finished", "status": status, "run_id": run.run_id},
                persist=False,
            )
            hub.publish(
                run.workspace_id, "agent.status",
                {"session_id": run.session_id, "status": status,
                 "actor": run.actor.get("name")},
            )

    # What the harness leaves in `test_summary` when nothing was verified.
    _NOTHING_VERIFIED = {
        "", "Not run.", "Tests have not run yet.", "No files were changed.",
    }

    def _report_outcome(self, run: AgentRun, merged: dict) -> None:
        """State the verified result: tests, verification and debugging.

        Only when something was actually checked — reporting "Not run." on a
        question nobody asked to verify is noise, not evidence.
        """
        summary = {
            "kind": "result",
            "message": merged.get("test_summary") or "",
            "test_summary": merged.get("test_summary") or "",
            "test_command": merged.get("test_command") or "",
            "verification_error": merged.get("verification_error") or "",
            "debug_error": merged.get("debug_error") or "",
            "debug_diagnosis": merged.get("debug_diagnosis") or "",
            "status": merged.get("status") or "",
        }
        worth_saying = (
            summary["test_summary"] not in self._NOTHING_VERIFIED
            or summary["verification_error"]
            or summary["debug_error"]
        )
        if worth_saying:
            self._publish(run, summary, persist=True, role="agent")

    def _on_node(self, run: AgentRun, node: str, update: dict) -> None:
        """Turn one finished graph node into events the panel can show."""
        kind, label = NODE_EVENTS.get(node, ("step", node))
        if node == "tools":
            self._on_tool_results(run, update)
            return
        payload: dict[str, Any] = {"kind": kind, "message": label, "node": node}
        if node == "intent_router":
            route = update.get("route", "")
            payload["message"] = {
                "planner": "Planning a multi-file change",
                "tools": "Inspecting the project directly",
                "llm": "Answering from project context",
                "resume": "Resuming a saved task",
            }.get(route, label)
            payload["route"] = route
        elif node == "generator":
            generated = list((update.get("generated_files") or {}).keys())
            if generated:
                payload["message"] = f"Generated {generated[-1]}"
                payload["path"] = generated[-1]
                payload["files"] = generated
        elif node == "verifier":
            error = update.get("verification_error") or ""
            payload["message"] = (
                f"Verification failed: {error}" if error
                else "Generated code passed syntax verification"
            )
            payload["ok"] = not error
        elif node == "debugger":
            payload["message"] = (
                update.get("debug_diagnosis") or "No safe repair was available"
            )
            payload["diagnosis"] = update.get("debug_diagnosis", "")
        elif node == "llm":
            # The closing text is published once, at the end of the run.
            return
        self._publish(run, payload, persist=True, role="agent")

    def _on_tool_results(self, run: AgentRun, update: dict) -> None:
        """Report each tool outcome, then sync any file it changed."""
        results = update.get("tool_results") or []
        # `tool_results` accumulates across the run, so only the entries added
        # since the last tools node are new — unless the planner started over,
        # which clears the list, and then every entry in it is.
        if len(results) < run.reported_results:
            run.reported_results = 0
        fresh = results[run.reported_results:]
        run.reported_results = len(results)
        changed: list[tuple[str, str]] = []
        for entry in fresh:
            result = entry.get("result") or {}
            change_id = result.get("change_id") or ""
            tool = entry.get("tool", "")
            arguments = entry.get("arguments") or {}
            self._publish(
                run,
                {
                    "kind": "tool",
                    "tool": tool,
                    "message": _tool_summary(tool, arguments, result),
                    "ok": bool(result.get("ok")),
                    "arguments": _safe_arguments(arguments),
                    "path": arguments.get("path", ""),
                    "change_id": change_id,
                    "error": result.get("error", ""),
                    "returncode": result.get("returncode"),
                    "stdout": (result.get("stdout") or "")[-4000:],
                    "stderr": (result.get("stderr") or "")[-4000:],
                },
                persist=True,
                role="agent",
            )
            if not result.get("ok"):
                continue
            path = arguments.get("path", "")
            if tool in WRITE_TOOLS and path:
                changed.append(("write", path))
            elif tool in DELETE_TOOLS and path:
                changed.append(("delete", path))
        for action, path in changed:
            self._sync_path(run, action, path)

    def _sync_path(self, run: AgentRun, action: str, path: str) -> None:
        """Merge a file RITZZ just changed into the live shared document."""
        if self._loop is None:
            return
        try:
            relative = store.normalise(path)
        except store.WorkspacePathError:
            return

        async def apply() -> None:
            """Push the new bytes into the CRDT so open editors converge."""
            if action == "delete":
                await documents.forget(run.workspace_id, relative)
                await hub.broadcast(
                    run.workspace_id, "tree.changed",
                    {"action": "deleted", "path": relative, "removed": [relative],
                     "by": "RITZZ"},
                )
                return
            try:
                content = await asyncio.to_thread(
                    store.read_text, run.workspace_id, relative
                )
            except (OSError, store.WorkspacePathError):
                # create_directory and similar have nothing to merge.
                await hub.broadcast(
                    run.workspace_id, "tree.changed",
                    {"action": "created", "path": relative, "by": "RITZZ"},
                )
                return
            document = await documents.apply_server_text(
                run.workspace_id, relative, content,
                {"id": "ritzz", "name": "RITZZ", "avatar_color": "#8b5cf6"},
                reason="agent",
            )
            await documents.flush(document, force=True)
            await hub.broadcast(
                run.workspace_id, "tree.changed",
                {"action": "created", "path": relative, "by": "RITZZ"},
            )

        try:
            asyncio.run_coroutine_threadsafe(apply(), self._loop).result(timeout=30)
        except Exception as exc:
            log.warning("Could not sync %s after an agent write: %s", relative, exc)
            self._publish(
                run,
                {"kind": "error",
                 "message": f"Wrote {relative} but could not refresh open editors: {exc}"},
                persist=True,
                role="system",
            )

    # ---- emit and approve ------------------------------------------------

    def _on_emit(self, run: AgentRun, event: dict) -> None:
        """Forward one `runtime.emit` call from the harness."""
        kind = event.get("kind", "event")
        payload = dict(event)
        payload["kind"] = {
            "patch": "patch",
            "task_plan": "plan",
            "codebase": "context",
        }.get(kind, kind)
        self._publish(run, payload, persist=True, role="agent")
        if kind == "task_plan":
            self._save_tasks(run, event.get("tasks") or [])

    def _on_approval(self, run: AgentRun, request: dict) -> bool:
        """Park the agent on a collaborator's decision about one change."""
        if run.cancelled.is_set():
            return False
        preview = request.get("preview") or {}
        arguments = request.get("arguments") or {}
        approval_id = uuid.uuid4().hex
        with SessionLocal() as session:
            session.add(
                ApprovalRequest(
                    id=approval_id,
                    workspace_id=run.workspace_id,
                    session_id=run.session_id,
                    change_id=preview.get("change_id"),
                    tool=request.get("tool", ""),
                    path=str(preview.get("path") or arguments.get("path") or ""),
                    reason=str(request.get("reason") or ""),
                    diff=str(preview.get("diff") or ""),
                    arguments=_safe_arguments(arguments),
                    preview={
                        "additions": preview.get("additions", 0),
                        "deletions": preview.get("deletions", 0),
                        "graph_impact": preview.get("graph_impact", []),
                    },
                    requested_by=str(run.actor.get("id", "")),
                )
            )
            session.commit()

        waiter = threading.Event()
        run.waiters[approval_id] = waiter
        with self._guard:
            self._by_approval[approval_id] = run
        self._publish(
            run,
            {
                "kind": "approval.requested",
                "approval_id": approval_id,
                "tool": request.get("tool", ""),
                "path": str(preview.get("path") or arguments.get("path") or ""),
                "reason": str(request.get("reason") or ""),
                "diff": str(preview.get("diff") or ""),
                "additions": preview.get("additions", 0),
                "deletions": preview.get("deletions", 0),
                "graph_impact": preview.get("graph_impact", []),
                "command": arguments.get("command", ""),
                "message": _approval_summary(request, preview, arguments),
            },
            persist=True,
            role="agent",
        )
        hub.publish(
            run.workspace_id, "agent.approval",
            {"session_id": run.session_id, "approval_id": approval_id,
             "path": str(preview.get("path") or ""), "tool": request.get("tool", "")},
        )

        granted = False
        timed_out = not waiter.wait(timeout=settings.approval_timeout_seconds)
        if timed_out:
            self._expire_approval(approval_id)
        else:
            granted = bool(run.decisions.pop(approval_id, False))
        run.waiters.pop(approval_id, None)
        with self._guard:
            self._by_approval.pop(approval_id, None)
        self._publish(
            run,
            {
                "kind": "approval.resolved",
                "approval_id": approval_id,
                "approved": granted,
                "message": (
                    "Change approved — applying it now."
                    if granted else
                    "Review timed out; the change was not applied."
                    if timed_out else
                    "Change rejected — nothing was written."
                ),
            },
            persist=True,
            role="agent",
        )
        return granted

    def decide(self, approval_id: str, approved: bool) -> bool:
        """Release the run parked on this approval; False when none is."""
        with self._guard:
            run = self._by_approval.get(approval_id)
        if run is None:
            return False
        run.decisions[approval_id] = approved
        waiter = run.waiters.get(approval_id)
        if waiter is not None:
            waiter.set()
        return True

    def _expire_approval(self, approval_id: str) -> None:
        """Mark an unanswered approval as expired."""
        with SessionLocal() as session:
            row = session.get(ApprovalRequest, approval_id)
            if row is not None and row.status == "pending":
                row.status = "expired"
                row.decided_at = _utcnow()
                session.commit()

    # ---- persistence and fan-out -----------------------------------------

    def _publish(
        self, run: AgentRun, event: dict, persist: bool = False, role: str = "agent"
    ) -> None:
        """Store an event and hand it to every live subscriber."""
        run.sequence += 1
        event = dict(event)
        event.setdefault("kind", "event")
        event["run_id"] = run.run_id
        event["session_id"] = run.session_id
        event["sequence"] = run.sequence
        event["at"] = _utcnow().isoformat()
        if persist:
            try:
                event["id"] = self._store_message(run, event, role)
            except Exception as exc:
                log.warning("Could not persist an agent event: %s", exc)
        if self._loop is None or self._loop.is_closed():
            return
        with self._guard:
            queues = list(self._subscribers.get(run.session_id, []))
        for queue in queues:
            try:
                self._loop.call_soon_threadsafe(queue.put_nowait, event)
            except RuntimeError:
                pass

    def _store_message(self, run: AgentRun, event: dict, role: str) -> int:
        """Append one row to the session transcript."""
        with SessionLocal() as session:
            row = AgentMessage(
                session_id=run.session_id,
                role=role,
                kind=str(event.get("kind", "event")),
                author_id=None if role != "user" else str(run.actor.get("id")),
                content=str(event.get("message") or "")[:200000],
                data={
                    key: value for key, value in event.items()
                    if key not in {"message", "id"}
                },
            )
            session.add(row)
            session.commit()
            return row.id

    def _save_tasks(self, run: AgentRun, tasks: list) -> None:
        """Mirror the plan's tasks so every collaborator sees progress."""
        if not tasks:
            return
        with SessionLocal() as session:
            for task in tasks:
                if not isinstance(task, dict) or not task.get("id"):
                    continue
                row = session.scalar(
                    select(AgentTask).where(
                        AgentTask.session_id == run.session_id,
                        AgentTask.task_id == task["id"],
                    )
                )
                if row is None:
                    row = AgentTask(
                        session_id=run.session_id,
                        workspace_id=run.workspace_id,
                        task_id=task["id"],
                    )
                    session.add(row)
                row.name = str(task.get("name", ""))[:300]
                row.description = str(task.get("description", ""))
                row.status = str(task.get("status", "pending"))
                row.attempts = int(task.get("attempts", 0) or 0)
                row.error = str(task.get("error", ""))
                row.affected_files = list(task.get("affected_files") or [])
                row.dependencies = list(task.get("dependencies") or [])
            session.commit()
        self._publish(
            run,
            {"kind": "tasks", "message": "Task progress updated", "tasks": [
                {
                    "id": task.get("id"), "name": task.get("name"),
                    "status": task.get("status"), "attempts": task.get("attempts", 0),
                    "affected_files": task.get("affected_files", []),
                    "error": task.get("error", ""),
                }
                for task in tasks if isinstance(task, dict)
            ]},
            persist=True,
        )

    def _set_session_status(self, session_id: str, status: str, run_id: str) -> None:
        """Keep the session row's status in step with its run."""
        with SessionLocal() as session:
            row = session.get(AgentSession, session_id)
            if row is not None:
                row.status = status
                row.last_run_id = run_id
                session.commit()


def _safe_arguments(arguments: dict) -> dict:
    """Trim tool arguments so a whole generated file never lands in an event."""
    trimmed = {}
    for key, value in (arguments or {}).items():
        if key.startswith("_"):
            continue
        if isinstance(value, str) and len(value) > 2000:
            trimmed[key] = value[:2000] + f"… ({len(value)} characters)"
        else:
            trimmed[key] = value
    return trimmed


def _tool_summary(tool: str, arguments: dict, result: dict) -> str:
    """One readable line describing what a tool did."""
    path = arguments.get("path", "")
    ok = bool(result.get("ok"))
    if not ok:
        detail = result.get("error") or "failed"
        if result.get("approval_denied"):
            detail = "not approved"
        return f"{tool}({path}) — {detail}"
    labels = {
        "read_file": f"Read {path}",
        "list_file": f"Listed {path or '.'}",
        "project_tree": "Inspected the project structure",
        "write_file": f"Wrote {path}",
        "generate_file": f"Created {path}",
        "update_file": f"Updated {path}",
        "delete_file": f"Deleted {path}",
        "create_directory": f"Created the folder {path}",
        "check_python_syntax": f"Checked the syntax of {path}",
        "check_dependencies": "Checked the declared dependencies",
        "analyze_code_quality": "Ran the static analysers",
        "list_file_changes": "Listed recent file changes",
        "list_task_progress": "Listed saved task progress",
        "visualize_knowledge_graph": "Refreshed the knowledge graph",
    }
    if tool in {"run_tests", "run_command", "install_dependencies"}:
        command = arguments.get("command", "")
        return f"Ran `{command}` — exit {result.get('returncode')}"
    return labels.get(tool, f"{tool}({path})")


def _approval_summary(request: dict, preview: dict, arguments: dict) -> str:
    """Explain the decision a reviewer is being asked to make."""
    tool = request.get("tool", "")
    path = preview.get("path") or arguments.get("path") or ""
    if path:
        return (
            f"RITZZ wants to {tool.replace('_', ' ')} {path} "
            f"(+{preview.get('additions', 0)} / -{preview.get('deletions', 0)})."
        )
    command = arguments.get("command", "")
    if command:
        return f"RITZZ wants to run `{command}`."
    return f"RITZZ wants to use {tool}."


runner = AgentRunner()
