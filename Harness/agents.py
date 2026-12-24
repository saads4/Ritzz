"""RITZZ's LangGraph workflow: retrieval, planning, generation, and repair."""
import ast
import json
import re
import uuid
from contextvars import copy_context
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from typing import TypedDict, Any

from ollama import chat, Message
from langgraph.graph import StateGraph, START, END

from codebase import CodebaseError, CodebaseKnowledgeBase
from tools import (
    TOOL_SCHEMA, execute_tool, TOOL_MAP, preview_file_patch, preview_rollback,
    check_arguments,
)
from history import ProjectHistory
from runtime import emit, project_root, request_approval, setting

MODEL = setting("MODEL", "qwen3:4b")
MAX_TOOL_ROUNDS = 8
MAX_REPAIRS = 2
MAX_DEBUG_ATTEMPTS = 3

# One process now serves many workspaces, so the knowledge base and the history
# store are cached per workspace root instead of being module-wide singletons.
_resource_lock = Lock()
_codebases: dict[str, CodebaseKnowledgeBase] = {}
_histories: dict[str, ProjectHistory] = {}


def get_history() -> ProjectHistory:
    """The history store for the workspace this run is bound to."""
    key = str(project_root())
    with _resource_lock:
        store = _histories.get(key)
        if store is None:
            store = _histories[key] = ProjectHistory(key)
    return store


def get_codebase() -> CodebaseKnowledgeBase:
    """The AST/vector knowledge base for the workspace this run is bound to."""
    key = str(project_root())
    with _resource_lock:
        knowledge = _codebases.get(key)
        if knowledge is None:
            knowledge = _codebases[key] = CodebaseKnowledgeBase(key)
    return knowledge


def release_workspace(root) -> None:
    """Drop a workspace's cached index handles, e.g. when it is deleted."""
    key = str(Path(root).resolve())
    with _resource_lock:
        knowledge = _codebases.pop(key, None)
        store = _histories.pop(key, None)
    for resource in (knowledge, store):
        try:
            if resource is not None:
                resource.close()
        except Exception:
            pass


class _HistoryProxy:
    """Keeps the original module-level `history.record(...)` call style."""

    def __getattr__(self, name):
        return getattr(get_history(), name)


history = _HistoryProxy()

class AgentState(TypedDict, total=False):
    """Tracks the chat, plan, tool work, and build progress for each run."""
    user_input: str
    messages: list
    tool_calls: list
    route: str
    pending_actions: list
    tool_purpose: str
    tool_results: list
    tasks: list
    files: list
    file_index: int
    generated_files: dict
    verification_error: str
    repair_attempts: int
    build_active: bool
    result: str
    session_id: str
    tool_rounds: int
    plan: dict
    approval_denied: bool
    repair_file_path: str
    repair_counts: dict
    retrieval_context: str
    retrieval_error: str
    test_command: str
    test_result: dict
    test_summary: str
    debug_error: str
    debug_attempts: int
    debug_diagnosis: str
    debug_patch_applied: bool
    resume_mode: bool

def _json_spans(text: str):
    """Yield balanced {...} spans from model output, earliest start first.

    A single greedy match runs from the first brace to the last one, so any
    JSON example mentioned in the model's prose swallows the real object and
    the parse fails. Scanning for balanced braces returns each candidate on
    its own, string contents and escapes respected.
    """
    for start, character in enumerate(text):
        if character != "{":
            continue
        depth = 0
        in_string = escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    yield text[start:index + 1]
                    break

def _json_object(raw: str) -> dict:
    """Pull a JSON object out of model output and turn it into a dictionary."""
    raw = (raw or "").strip()
    # Deliberation the model leaves in the body routinely quotes JSON; what it
    # means as output is whatever follows the closing marker.
    if "</think>" in raw:
        raw = raw.rpartition("</think>")[2].strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    for candidate in _json_spans(raw):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Model did not return a JSON object.")

def _model(messages, tools=None):
    """Send a prompt to the local Ollama model and return its response."""
    return chat(model=MODEL, messages=messages, tools=tools, think=False)

_EXPLAIN_REQUEST = re.compile(
    r"\b(explain|describe|summari[sz]e|what|why|which|who|where|"
    r"how (?:does|do|did|is|are|would|should)|walk me through|tell me about)\b",
    re.IGNORECASE,
)
_CHANGE_REQUEST = re.compile(
    r"\b(create|add|implement|build|generate|write|refactor|rename|move|"
    r"delete|remove|fix|repair|debug|correct|convert|migrate|update|"
    r"run the tests|run tests|pytest|test suite)\b",
    re.IGNORECASE,
)

def _forced_route(user_input: str) -> str:
    """The route a request plainly needs when the classifier shrugs.

    The classifier is a small model emitting JSON, and anything it cannot be
    read from falls back to plain chat. For a request to change or fix code
    that failure is not harmless: the model describes a fix instead of making
    one. This fires only when the classifier chose llm, and never for a
    request phrased as a question.
    """
    text = (user_input or "").strip()
    if not text or text.endswith("?") or _EXPLAIN_REQUEST.search(text):
        return ""
    return "planner" if _CHANGE_REQUEST.search(text) else ""

def intent_router(state: AgentState):
    """Decide whether to answer directly, use a tool, or start a build plan."""
    if state.get("resume_mode"):
        return {"route": "resume"}
    context = state.get("retrieval_context", "")
    response = _model([
        {"role": "system", "content": """Classify the request into exactly one route.
Return JSON only: {"route":"llm"}, {"route":"tools","tool":{"name":"...","arguments":{...}}},
or {"route":"planner"}.
Use llm for explanations, questions, discussion and reasoning.
Use tools for explicit direct actions such as reading/listing a named file,
checking dependencies, running a requested test, or auditing code quality. For quality
audits or quality-fix requests, call analyze_code_quality before suggesting code changes.
Use planner for feature implementation. For quality fixes, use update_file with minimal
exact-text diffs after reviewing the analyzer report.
Only choose tool names from the supplied list in the user prompt.
Available tools: """ + ", ".join(TOOL_MAP.keys()) +
         "\n\nRelevant codebase context:\n" + context},
        {"role": "user", "content": state["user_input"]}
    ])
    try:
        decision = _json_object(response.message.content)
    except (ValueError, json.JSONDecodeError) as exc:
        emit("reasoning", f"Could not read the route classifier's answer: {exc}",
             degraded=True)
        decision = {"route": "llm"}
    route = decision.get("route", "llm")
    if route == "tools":
        tool = decision.get("tool") or {}
        name = tool.get("name")
        if name not in TOOL_MAP:
            route = "llm"
        else:
            return {
                "route": "tools",
                "pending_actions": [{"name": name, "arguments": tool.get("arguments", {})}],
                "tool_purpose": "direct"
            }
    if route == "planner":
        return {"route": "planner", "build_active": True, "tool_purpose": "build_inspection"}
    if _forced_route(state["user_input"]) == "planner":
        emit("reasoning",
             "This request asks for a change rather than an explanation, "
             "so RITZZ is planning the work instead of answering.")
        return {"route": "planner", "build_active": True, "tool_purpose": "build_inspection"}
    return {"route": "llm", "tool_purpose": "normal"}

def retrieve_code_context(state: AgentState):
    """Refresh changed source files and add code plus graph context before reasoning."""
    try:
        knowledge = get_codebase()
        report = knowledge.index()
        context = knowledge.retrieve(state["user_input"])
        if report["changed_files"] or report["deleted_files"]:
            emit(
                "codebase",
                f"Updated {len(report['changed_files'])} file(s), "
                f"removed {len(report['deleted_files'])}; "
                f"stored {report['chunks_written']} chunk(s).",
                changed_files=report["changed_files"],
                deleted_files=report["deleted_files"],
            )
        if report["parse_errors"]:
            warning = "Files skipped during indexing:\n" + "\n".join(report["parse_errors"])
            emit("codebase", warning, parse_errors=report["parse_errors"])
            context += "\n\n" + warning
        error = ""
    except CodebaseError as exc:
        error = str(exc)
        context = "Codebase retrieval is unavailable. " + error
        emit("codebase", error, degraded=True)

    messages = list(state.get("messages", []))
    system_position = 1 if messages and messages[0].get("role") == "system" else 0
    messages.insert(
        system_position,
        {"role": "system", "content": "Relevant code and knowledge-graph context:\n" + context},
    )
    return {
        "messages": messages,
        "retrieval_context": context,
        "retrieval_error": error,
    }

def route_from_intent(state):
    """Return the route chosen by the intent router."""
    return state.get("route", "llm")

def resume_task_node(state: AgentState):
    """Re-enter the existing build nodes from a saved plan snapshot."""
    return {
        "resume_mode": False,
        "tool_purpose": state.get("tool_purpose", "build_write"),
    }

def route_after_resume(state):
    """Continue at the first unverified build stage saved in PostgreSQL."""
    if state.get("pending_actions"):
        return "tools"
    if state.get("test_result") and not state["test_result"].get("ok"):
        return "debugger"
    tasks = state.get("tasks", [])
    if tasks and all(task.get("status") == "completed" for task in tasks):
        return "llm"
    if state.get("verification_error"):
        return "generator"
    if state.get("build_active"):
        if state.get("file_index", 0) < len(state.get("files", [])):
            return "generator"
        return "verifier"
    return "llm"

def _normalise_tasks(plan, files):
    """Assign stable IDs and validate task dependencies and file ownership."""
    specs = plan.get("tasks", [])
    if not isinstance(specs, list) or not specs:
        specs = [
            {"name": f"Implement {item['path']}", "description": item.get("purpose", "")}
            for item in files
        ]
    names = {}
    tasks = []
    valid_paths = {
        item["path"] for item in files
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }
    for spec in specs:
        spec = spec if isinstance(spec, dict) else {}
        task_id = f"task-{uuid.uuid4().hex[:12]}"
        name = str(spec.get("name", "")).strip() or "Implementation task"
        names.setdefault(name, []).append(task_id)
        tasks.append({
            "id": task_id,
            "name": name,
            "description": str(spec.get("description", "")).strip(),
            "dependencies": [],
            "affected_files": [],
            "status": "pending",
            "attempts": 0,
            "error": "",
            "_dependency_refs": spec.get("dependencies", spec.get("depends_on", [])),
            "_file_refs": spec.get("affected_files", []),
        })

    for task in tasks:
        references = task.pop("_dependency_refs")
        if not isinstance(references, list):
            references = []
        for reference in references:
            if isinstance(reference, str) and len(names.get(reference, [])) == 1:
                task["dependencies"].append(names[reference][0])
            elif isinstance(reference, int) and 0 <= reference < len(tasks):
                task["dependencies"].append(tasks[reference]["id"])
        task["dependencies"] = [
            item for item in dict.fromkeys(task["dependencies"]) if item != task["id"]
        ]
        references = task.pop("_file_refs")
        task["affected_files"] = sorted({
            path for path in references
            if isinstance(path, str) and path in valid_paths
        }) if isinstance(references, list) else []
        if not task["affected_files"]:
            task["affected_files"] = sorted(valid_paths)
    graph = {task["id"]: set(task["dependencies"]) for task in tasks}
    visiting = set()
    visited = set()

    def visit(task_id):
        """Reject a plan whose task dependencies contain a cycle."""
        if task_id in visiting:
            raise ValueError("Planner returned cyclic task dependencies.")
        if task_id in visited:
            return
        visiting.add(task_id)
        for dependency in graph[task_id]:
            visit(dependency)
        visiting.remove(task_id)
        visited.add(task_id)

    for task_id in graph:
        visit(task_id)
    plan["tasks"] = tasks
    return tasks

def _task_progress(tasks, paths=None, status="in_progress", error="", retry=False):
    """Change task state only from observed generation, tool, or verification results."""
    selected_paths = set(paths or [])
    by_id = {task.get("id"): task for task in tasks}
    for task in tasks:
        affected = set(task.get("affected_files", []))
        if selected_paths and affected and not selected_paths.intersection(affected):
            continue
        if status == "in_progress":
            dependencies = task.get("dependencies", [])
            if any(
                by_id.get(dependency, {}).get("status") != "completed"
                for dependency in dependencies
            ):
                continue
            if retry and task.get("status") == "failed":
                task["attempts"] = task.get("attempts", 0) + 1
            task["error"] = ""
        elif status == "failed":
            task["error"] = error
        task["status"] = status
    return tasks

def _persist_task_state(state, updates=None, run_status=None):
    """Save compact LangGraph progress so an interrupted plan can resume."""
    snapshot = {
        key: state.get(key) for key in (
            "user_input", "plan", "tasks", "files", "file_index", "generated_files",
            "verification_error", "repair_attempts", "repair_file_path", "build_active",
            "tool_purpose", "pending_actions", "tool_results", "test_command",
            "test_result", "test_summary", "debug_error", "debug_attempts",
            "debug_diagnosis", "debug_patch_applied",
        )
    }
    snapshot.update(updates or {})
    tasks = snapshot.get("tasks") or []
    if not tasks or not state.get("session_id"):
        return updates or {}
    if run_status is None:
        statuses = {task.get("status") for task in tasks}
        run_status = (
            "completed" if statuses == {"completed"}
            else "failed" if "failed" in statuses
            else "in_progress"
        )
    history.save_task_run(
        state["session_id"], state["session_id"], snapshot, tasks, run_status
    )
    return updates or {}

def _task_status_for_write(state, results, test_result, test_command):
    """Derive task states from file-write and test outcomes, never model claims."""
    tasks = [dict(task) for task in state.get("tasks", [])]
    writes = [
        item for item in list(state.get("tool_results", [])) + results
        if item.get("tool") in {"write_file", "generate_file", "update_file"}
    ]
    if not writes:
        return tasks
    successful = {
        item.get("arguments", {}).get("path") for item in writes
        if item.get("result", {}).get("ok")
    }
    failures = [
        item for item in writes if not item.get("result", {}).get("ok")
    ]
    affected = set().union(*(
        set(task.get("affected_files", [])) for task in tasks
    )) if tasks else set()
    if failures:
        _task_progress(
            tasks, affected, "failed",
            "A file write failed or its approval was declined.",
        )
    elif test_result and not test_result.get("ok"):
        _task_progress(tasks, affected, "failed", "The test command failed.")
    elif not test_command or (test_result and test_result.get("ok")):
        by_id = {task["id"]: task for task in tasks}
        completed = {
            task["id"] for task in tasks if task.get("status") == "completed"
        }
        pending = {
            task["id"] for task in tasks
            if task["id"] not in completed
            and set(task.get("affected_files", [])).issubset(successful)
        }
        while pending:
            ready = [
                task_id for task_id in pending
                if all(
                    dependency in completed or dependency not in by_id
                    for dependency in by_id[task_id].get("dependencies", [])
                )
            ]
            if not ready:
                break
            for task_id in ready:
                by_id[task_id]["status"] = "completed"
                by_id[task_id]["error"] = ""
                pending.remove(task_id)
                completed.add(task_id)
    return tasks

def llm_node(state: AgentState):
    """Ask the model for an answer or tool call and save the response."""
    messages = list(state["messages"])
    if state.get("build_active"):
        context = {
            "original_request": state["user_input"],
            "implementation_plan": state.get("plan", {}),
            "generated_files": list(state.get("generated_files", {}).keys()),
            "verification": state.get("verification_error") or "Passed",
            "file_write_results": state.get("tool_results", [])[-10:],
            "retrieval_context": state.get("retrieval_context", ""),
            "test_summary": state.get("test_summary", "Not run."),
            "debug_attempts": state.get("debug_attempts", 0),
            "repair_attempts": state.get("repair_attempts", 0),
            "debug_diagnosis": state.get("debug_diagnosis", ""),
            "debug_error": state.get("debug_error", ""),
        }
        messages = [
            {"role": "system", "content": """You are RITZZ's completion reviewer.
Use the supplied project state and original request. If complete, begin with [DONE].
If work remains, begin with [CONTINUE] followed by a concise description of the missing work.
Do not claim that files were written or tests passed unless tool results prove it.
Treat test_summary and debug_error as authoritative; report any unresolved test failure."""},
            {"role": "user", "content": state["user_input"]},
            {"role": "assistant", "content": "Current implementation state: " + json.dumps(context, default=str)}
        ]
    response = _model(messages, tools=TOOL_SCHEMA)
    assistant_message = response.message
    updates = {
        "messages": list(state["messages"]) + [assistant_message],
        "tool_calls": assistant_message.tool_calls or [],
        "tool_rounds": state.get("tool_rounds", 0) + 1
    }
    if not updates["tool_calls"]:
        written = _text_tool_call(getattr(assistant_message, "content", "") or "")
        if written:
            emit("tool",
                 f"RITZZ wrote out a {written['name']} call instead of making one; "
                 "running it through the usual review.")
            updates["pending_actions"] = [written]
            updates["tool_purpose"] = (
                "direct_edit" if written["name"] in _WRITE_TOOLS else "direct"
            )
    return updates

_WRITE_TOOLS = {"write_file", "generate_file", "update_file", "delete_file"}


def _text_tool_call(content: str):
    """A tool call the model typed out instead of making.

    Small models often answer a request to change code with the JSON for the
    call rather than emitting a call, which ends the turn with the work only
    described. Such a reply is taken up only when it is unambiguous: the whole
    reply is one JSON object naming a known tool, with arguments that pass the
    same validation as any other call. It then runs through the usual preview,
    diff and approval path, so nothing is written without review.
    """
    text = (content or "").strip()
    if "</think>" in text:
        text = text.rpartition("</think>")[2].strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text).strip()
    # The reply must be the call itself, not prose that mentions one.
    if not text.startswith("{") or not text.endswith("}"):
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    name = parsed.get("name") or parsed.get("tool")
    if not isinstance(name, str) or name not in TOOL_MAP:
        return None
    arguments = parsed.get("arguments")
    if not isinstance(arguments, dict):
        # Some replies put the arguments beside the name rather than under it.
        arguments = {
            key: value for key, value in parsed.items()
            if key not in {"name", "tool", "arguments"}
        }
    if check_arguments(name, arguments):
        return None
    return {"name": name, "arguments": arguments, "source": "text"}

def _patch_impact(path):
    """Return graph entities that may be affected by changing one source file."""
    try:
        knowledge = get_codebase()
        knowledge.refresh_graph()
        return knowledge.affected_entities([path])
    except CodebaseError as exc:
        return [{"warning": f"Graph impact lookup unavailable: {exc}"}]

def _refresh_index_after_patch(path):
    """Refresh graph data after a write and report any vector-index limitation."""
    try:
        knowledge = get_codebase()
        graph_report = knowledge.refresh_graph()
    except CodebaseError as exc:
        emit("codebase", f"Could not refresh the AST graph after {path}: {exc}",
             degraded=True)
        return {"index_warning": str(exc)}
    result = {"graph_refresh": graph_report}
    try:
        result["vector_refresh"] = knowledge.index()
    except CodebaseError as exc:
        result["index_warning"] = str(exc)
        emit("codebase", f"AST graph refreshed; vector index update failed: {exc}",
             degraded=True)
    return result

def _execute_action(action):
    """Run one tool action, including approval and denial handling."""
    name = action["name"]
    args = dict(action.get("arguments", {}))
    execution_args = dict(args)
    preview = None
    if name in {"write_file", "generate_file", "update_file", "delete_file"}:
        try:
            preview = preview_file_patch(name, args)
        except (OSError, RuntimeError, ValueError) as exc:
            return {
                "tool": name, "arguments": args,
                "result": {"ok": False, "error": f"Could not prepare a safe diff: {exc}"},
            }
    elif name == "rollback_file_change":
        try:
            preview = preview_rollback(args.get("change_id", ""), history)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            return {
                "tool": name, "arguments": args,
                "result": {"ok": False, "error": f"Could not prepare rollback: {exc}"},
            }

    change_id = str(uuid.uuid4()) if preview else ""
    impact = _patch_impact(preview["path"]) if preview and name != "rollback_file_change" else []
    additions = deletions = 0
    if preview:
        lines = preview["diff"].splitlines()
        additions = sum(line.startswith("+") and not line.startswith("+++") for line in lines)
        deletions = sum(line.startswith("-") and not line.startswith("---") for line in lines)
        emit(
            "patch",
            f"{preview['path']} (+{additions} / -{deletions})\n{preview['diff']}",
            change_id=change_id,
            path=preview["path"],
            diff=preview["diff"],
            additions=additions,
            deletions=deletions,
            operation=name,
            graph_impact=impact[:20],
        )

    if preview and name in {"write_file", "generate_file", "update_file", "delete_file"}:
        execution_args["_expected_sha256"] = preview["before_sha256"]
    store = get_history()
    result = execute_tool(name, execution_args, history_store=store)
    if result.get("needs_approval"):
        approval_preview = None
        if preview:
            approval_preview = {
                "change_id": change_id,
                "path": preview["path"],
                "diff": preview["diff"],
                "additions": additions,
                "deletions": deletions,
                "graph_impact": impact[:20],
            }
        granted = request_approval(
            name, args, result.get("reason", "Approval required"), approval_preview
        )
        if granted:
            result = execute_tool(
                name, execution_args, approved=True, history_store=store
            )
        else:
            result = {
                "ok": False, "approval_denied": True,
                "error": "The operation was not approved.",
            }

    patch_status = ""
    if preview:
        if result.get("ok"):
            patch_status = "applied" if preview["changed"] else "no_change"
        else:
            patch_status = "rejected" if result.get("approval_denied") else "failed"
        patch_record = {
            "change_id": change_id,
            "session_id": action.get("session_id", "default"),
            **preview,
            "status": patch_status,
            "rollback_of": preview.get("rollback_of"),
        }
        try:
            store.save_patch(patch_record)
        except (OSError, RuntimeError) as exc:
            result["patch_history_warning"] = str(exc)
            emit("patch", f"Could not persist patch history: {exc}", degraded=True)
        if patch_status == "applied":
            result.update(_refresh_index_after_patch(preview["path"]))
        if patch_status in {"applied", "no_change"}:
            result["change_id"] = change_id
        elif patch_status == "rejected":
            result["change_id"] = change_id
            emit("patch", f"Rejected; no file changes were applied to {preview['path']}.",
                 change_id=change_id, path=preview["path"], status="rejected")
    return {"tool": name, "arguments": args, "result": result}

def _test_summary(result, command):
    """Keep test outcomes and useful failure details in the agent state."""
    if result.get("approval_denied"):
        return "Tests were not run because approval was declined."
    if result.get("ok"):
        return f"Tests passed: {command}"
    output = "\n".join(
        part for part in (
            result.get("stderr", ""), result.get("stdout", ""), result.get("error", "")
        ) if part
    )
    reason = "Tests timed out." if result.get("timed_out") else "Tests failed."
    return f"{reason} Command: {command}\n{output[-12000:]}"

def _add_quality_impact(results):
    """Attach graph/RAG context to quality findings before the model reviews them."""
    for entry in results:
        outcome = entry.get("result", {})
        report = outcome.get("result") if outcome.get("ok") else None
        if entry.get("tool") != "analyze_code_quality" or not isinstance(report, dict):
            continue
        findings = report.get("findings", [])
        if not findings:
            continue
        try:
            knowledge = get_codebase()
            knowledge.index()
            for finding in findings[:8]:
                query = (
                    f"{finding.get('file', '')}:{finding.get('line', '')} "
                    f"{finding.get('rule', '')} {finding.get('message', '')}"
                )
                finding["related_code_context"] = knowledge.retrieve(
                    query, limit=2, max_context_chars=1400
                )
        except CodebaseError as exc:
            report["retrieval_warning"] = str(exc)
            emit("codebase", f"Could not add quality impact context: {exc}", degraded=True)

def _run_tool_actions(parallel, sequential):
    """Run independent inspections together and keep mutations in order."""
    results = []
    if parallel:
        # Worker threads start with an empty context, so each one is handed a
        # copy of this run's workspace, emitter, and approval settings.
        with ThreadPoolExecutor(max_workers=min(4, len(parallel))) as pool:
            future_actions = {
                pool.submit(copy_context().run, _execute_action, action): action
                for action in parallel
            }
            completed = {
                id(future_actions[future]): future.result()
                for future in as_completed(future_actions)
            }
            results.extend(completed[id(action)] for action in parallel)
    results.extend(_execute_action(action) for action in sequential)
    return results

def _run_build_checks(state, purpose, results):
    """Run tests only after applied build or debug changes, then save the outcome."""
    test_entry = None
    test_summary = state.get("test_summary", "")
    patch_applied = False
    test_command = state.get("test_command", "")
    if purpose in {"build_write", "direct", "direct_edit"}:
        writes = [
            entry for entry in results
            if entry["tool"] in {"write_file", "generate_file", "update_file"}
        ]
        # Judge each target file, not each call: when a file is written and a
        # later redundant call for the same path is refused, the file is still
        # on disk and the tests should run.
        per_path: dict[str, bool] = {}
        for entry in writes:
            path = str(entry.get("arguments", {}).get("path", ""))
            per_path[path] = per_path.get(path, False) or bool(entry["result"].get("ok"))
        if writes and all(per_path.values()):
            if not test_command:
                test_command = _select_test_command({"test_command": ""})
            test_summary = "No test suite detected; generated files passed syntax checks."
            if test_command:
                test_entry = _execute_action({
                    "name": "run_tests",
                    "arguments": {"command": test_command, "timeout": 180},
                })
        elif writes:
            test_summary = "Tests were not run because one or more file writes failed."
        else:
            # Nothing was written, so there is nothing to say about writes.
            test_summary = state.get("test_summary", "") or "No files were changed."
    elif purpose == "debug_patch":
        patches = [entry for entry in results if entry["tool"] == "update_file"]
        patch_applied = any(entry["result"].get("ok") for entry in patches)
        if patches:
            test_summary = "Tests were not rerun because no proposed diff was applied."
        if patch_applied and state.get("test_command"):
            test_entry = _execute_action({
                "name": "run_tests",
                "arguments": {"command": state["test_command"], "timeout": 180},
            })
    if test_entry:
        results.append(test_entry)
        test_summary = _test_summary(test_entry["result"], test_command)
    else:
        # A run the model asked for itself is still a run: report its outcome
        # rather than a stale "no test suite detected".
        ran = [entry for entry in results if entry["tool"] == "run_tests"]
        if ran:
            test_entry = ran[-1]
            command = str(test_entry.get("arguments", {}).get("command", "")) \
                or test_command
            test_command = test_command or command
            test_summary = _test_summary(test_entry["result"], command)
    debug_error = state.get("debug_error", "")
    if test_entry and test_entry["result"].get("ok"):
        debug_error = ""
    elif test_entry and not test_entry["result"].get("approval_denied"):
        debug_error = test_summary
    return test_entry, test_summary, debug_error, patch_applied, test_command

def _dedupe_actions(actions):
    """Drop repeated identical tool calls from the same round.

    Small models sometimes emit one call twice in a single round. For a read
    that is wasted work; for a write it is actively wrong, because the first
    call succeeds and the second is refused ("already exists"), which made
    _run_build_checks treat the successful write as a failed one and skip the
    test run.
    """
    seen = set()
    unique = []
    for action in actions:
        fingerprint = json.dumps(
            [action.get("name"), action.get("arguments")],
            sort_keys=True, ensure_ascii=False, default=str,
        )
        if fingerprint in seen:
            emit("tool", f"Ignored a repeated {action.get('name')} call in the same round.")
            continue
        seen.add(fingerprint)
        unique.append(action)
    return unique

def tool_node(state: AgentState):
    """Run pending tools and send their results back into the conversation."""
    actions = list(state.get("pending_actions", []))
    actions.extend({
        "name": call.function.name,
        "arguments": call.function.arguments,
        "source": "llm",
    } for call in state.get("tool_calls", []))
    for action in actions:
        action.setdefault("session_id", state.get("session_id", "default"))
    actions = _dedupe_actions(actions)
    # Run independent read-only operations concurrently; writes and commands stay sequential.
    parallel, sequential = [], []
    for action in actions:
        name = action.get("name")
        if name in {"read_file", "list_file", "project_tree", "check_python_syntax", "check_dependencies"}:
            parallel.append(action)
        else:
            sequential.append(action)
    results = _run_tool_actions(parallel, sequential)
    purpose = state.get("tool_purpose", "normal")
    if purpose == "normal" and any(
        action.get("source") == "llm"
        and action.get("name") in {"write_file", "generate_file", "update_file"}
        for action in actions
    ):
        purpose = "direct_edit"
    test_entry, test_summary, debug_error, debug_patch_applied, test_command = _run_build_checks(
        state, purpose, results
    )
    _add_quality_impact(results)
    messages = list(state["messages"])
    for action, entry in zip(parallel + sequential, results):
        if action.get("source") == "llm":
            messages.append(Message(
                role="tool",
                tool_name=entry["tool"],
                content=json.dumps(entry["result"], ensure_ascii=False, default=str)
            ))
    if purpose != "normal":
        messages.append({
            "role": "user",
            "content": "Latest tool execution results:\n" +
                json.dumps(results, ensure_ascii=False, default=str)
        })
    history.record(state.get("session_id", "default"), "tool_execution", {"results": results})
    tasks = _task_status_for_write(
        state,
        results,
        test_entry.get("result") if test_entry else None,
        test_command,
    )
    updates = {
        "messages": messages,
        "tool_calls": [],
        "pending_actions": [],
        "tool_purpose": purpose,
        "tool_results": list(state.get("tool_results", [])) + results,
        "approval_denied": any(x["result"].get("approval_denied") for x in results),
        "test_result": test_entry["result"] if test_entry else None,
        "test_summary": test_summary,
        "debug_error": debug_error,
        "debug_patch_applied": debug_patch_applied,
        "test_command": test_command,
        "tasks": tasks,
    }
    _persist_task_state(state, updates)
    return updates

def route_after_tools(state):
    """Choose the next step after tools finish."""
    purpose = state.get("tool_purpose", "normal")
    if purpose == "build_inspection":
        return "generator"
    if purpose == "build_write":
        result = state.get("test_result") or {}
        return "debugger" if result and not result.get("ok") and not result.get("approval_denied") else "llm"
    if purpose in {"direct", "direct_edit"}:
        result = state.get("test_result") or {}
        return "debugger" if result and not result.get("ok") and not result.get("approval_denied") else "llm"
    if purpose == "debug_patch":
        result = state.get("test_result") or {}
        if (
            state.get("debug_patch_applied")
            and not result.get("ok")
            and not result.get("approval_denied")
            and state.get("repair_attempts", 0) + state.get("debug_attempts", 0)
            < MAX_DEBUG_ATTEMPTS
        ):
            return "debugger"
        return "llm"
    return "llm"

def planner_node(state: AgentState):
    """Have the model turn the request into files and tasks for the build."""
    response = _model([
        {"role": "system", "content": """You are RITZZ's implementation planner.
Return valid JSON only:
{
 "project_summary":"...",
 "inspect_tools":[{"name":"project_tree","arguments":{"path":".","max_depth":3}}],
 "files":[{"path":"relative/path.ext","purpose":"what this file must contain"}],
 "tasks":[{"name":"task","description":"implementation detail",
           "depends_on":["earlier task name"],"affected_files":["relative/path.ext"]}],
 "tests":[{"description":"how to verify the result"}],
 "test_command":"existing safe test command, or empty string if none exists"
}
Plan all files needed, not just one. Inspect existing project files when useful using only
read_file, list_file, project_tree, check_dependencies, analyze_code_quality. Do not
generate code and do not request write operations. Use a project's existing test command
when available; do not invent commands or test files. Keep paths relative to the project.
Do not invent unrelated files."""},
        {"role": "user", "content": (
            state["user_input"] + "\n\nRelevant codebase context:\n" +
            state.get("retrieval_context", "")
        )}
    ])
    plan = _json_object(response.message.content)
    files = plan.get("files", [])
    if not isinstance(files, list) or not files:
        raise ValueError("Planner returned no target files.")
    if any(
        not isinstance(item, dict) or not isinstance(item.get("path"), str)
        or not item["path"].strip()
        for item in files
    ):
        raise ValueError("Planner returned an invalid target file.")
    tasks = _normalise_tasks(plan, files)
    allowed = {"read_file", "list_file", "project_tree", "check_dependencies", "analyze_code_quality"}
    inspect = plan.get("inspect_tools", [])
    for action in inspect:
        if action.get("name") not in allowed:
            raise ValueError(f"Unsupported inspection tool: {action.get('name')}")
    history.record(state.get("session_id", "default"), "implementation_plan", plan)
    updates = {
        "plan": plan,
        "files": files,
        "file_index": 0,
        "generated_files": {},
        "tasks": tasks,
        "pending_actions": inspect,
        "tool_purpose": "build_inspection",
        "tool_results": [],
        "test_command": _select_test_command(plan),
        "test_summary": "Tests have not run yet.",
        "test_result": None,
        "debug_error": "",
        "debug_attempts": 0,
        "debug_diagnosis": "",
        "debug_patch_applied": False,
    }
    _persist_task_state(state, updates, "in_progress")
    emit(
        "task_plan",
        plan.get("project_summary", "Implementation plan ready."),
        plan=plan,
        tasks=[
            {"id": task["id"], "name": task["name"], "description": task["description"],
             "status": task["status"], "affected_files": task["affected_files"],
             "dependencies": task["dependencies"]}
            for task in tasks
        ],
        files=[item.get("path") for item in files if isinstance(item, dict)],
        test_command=updates["test_command"],
    )
    return updates

def _select_test_command(plan):
    """Prefer a planner-selected command, then detect an existing pytest suite."""
    command = plan.get("test_command", "")
    if command is not None and not isinstance(command, str):
        raise ValueError("Planner returned an invalid test command.")
    if command:
        if len(command) > 1000:
            raise ValueError("Planner returned an invalid test command.")
        if command.strip():
            return command.strip()
    # The workspace this run is bound to, never the server's working directory:
    # one process serves many workspaces, and a cwd-relative search can find
    # another project's tests -- including the server's own.
    root = project_root()
    test_files = list(root.glob("test_*.py")) + list(root.glob("*_test.py"))
    for folder in (root / "tests", root / "test"):
        if folder.is_dir():
            test_files.extend(folder.rglob("test_*.py"))
            test_files.extend(folder.rglob("*_test.py"))
    planned_files = plan.get("files", [])
    if isinstance(planned_files, list):
        test_files.extend(
            Path(item["path"]) for item in planned_files
            if isinstance(item, dict)
            and isinstance(item.get("path"), str)
            and (Path(item["path"]).name.startswith("test_")
                 or Path(item["path"]).name.endswith("_test.py"))
        )
    return "python -m pytest -q" if test_files else ""

def route_after_planner(state):
    """Inspect project files first when the plan requests it."""
    return "tools" if state.get("pending_actions") else "generator"

def generator_node(state: AgentState):
    """Generate or repair one file at a time from the implementation plan."""
    files = state["files"]
    index = state.get("file_index", 0)
    repair_path = state.get("repair_file_path", "")
    target = next(
        (item for item in files if item["path"] == repair_path),
        None,
    ) if state.get("verification_error") and repair_path else None
    if target is None:
        target = files[min(index, len(files) - 1)]
    path = target["path"]
    existing = state.get("generated_files", {}).get(path, "")
    error = state.get("verification_error", "")
    if error:
        system = "You are a code repair engine. Return the complete corrected file only."
        prompt = f"""Request: {state['user_input']}
Target file: {path}
Purpose: {target.get('purpose','')}
Relevant codebase context:
{state.get('retrieval_context', '')}
Current complete file:
{existing}
Verification error:
{error}
Fix the error while preserving intended behavior. Return the complete file content only."""
    else:
        system = """You are RITZZ's code generator. Return only the complete contents
of the requested file, without Markdown fences. Follow existing project conventions.
Do not use placeholders, TODO-only implementations, or omit required imports."""
        prompt = f"""Original request:
{state['user_input']}

Implementation plan:
{json.dumps(state.get('plan', {}), indent=2)}

Target file:
{json.dumps(target, indent=2)}

Relevant inspection/tool results:
{json.dumps(state.get('tool_results', [])[-12:], indent=2, default=str)}

Relevant codebase context:
{state.get('retrieval_context', '')}

Generate the complete contents for this file only."""
    response = _model([
        {"role": "system", "content": system},
        {"role": "user", "content": prompt}
    ])
    code = response.message.content.strip()
    # Deliberation left in the reply is prose, and prose in a .py file is a
    # syntax error the repair loop cannot talk its way out of.
    code = split_thinking(code)[1] or code
    code = re.sub(r"^```[a-zA-Z0-9_+-]*\s*", "", code)
    code = re.sub(r"\s*```$", "", code)
    generated = dict(state.get("generated_files", {}))
    generated[path] = code
    tasks = [dict(task) for task in state.get("tasks", [])]
    _task_progress(tasks, [path], "in_progress", retry=bool(error))
    counts = dict(state.get("repair_counts", {}))
    if error:
        counts[path] = counts.get(path, 0) + 1
    updates = {
        "generated_files": generated,
        "file_index": index if error else index + 1,
        "verification_error": "",
        "repair_file_path": "",
        "repair_attempts": state.get("repair_attempts", 0) + (1 if error else 0),
        "repair_counts": counts,
        "tasks": tasks,
    }
    _persist_task_state(state, updates, "in_progress")
    return updates

def route_after_generator(state):
    """Keep generating files, or verify the generated code when finished."""
    if state.get("verification_error"):
        return "verifier"
    if state.get("file_index", 0) < len(state.get("files", [])):
        return "generator"
    return "verifier"

def _debug_graph_context(state, failure):
    """Refresh changed code and retrieve the entities connected to a failure."""
    try:
        knowledge = get_codebase()
        report = knowledge.index()
        context = knowledge.retrieve(failure, limit=4, max_context_chars=6000)
        if report["parse_errors"]:
            context += "\nIndexing notes: " + "; ".join(report["parse_errors"])
        return context
    except CodebaseError as exc:
        emit("codebase", f"Could not retrieve debugging context: {exc}", degraded=True)
        return f"RAG/graph lookup unavailable: {exc}\n{state.get('retrieval_context', '')}"

def _validated_patch_actions(fixes):
    """Keep only exact, unique diffs that match the current project contents."""
    actions = []
    rejected = []
    seen_paths = set()
    for fix in fixes[:5]:
        if not isinstance(fix, dict):
            rejected.append("Ignored a malformed patch.")
            continue
        path = fix.get("path")
        old_text = fix.get("old_text")
        new_text = fix.get("new_text")
        if (
            not isinstance(path, str)
            or not isinstance(old_text, str)
            or not isinstance(new_text, str)
            or not old_text.strip()
            or old_text == new_text
            or len(old_text) > 4000
            or len(new_text) > 4000
            or path in seen_paths
        ):
            rejected.append(f"Skipped an invalid or duplicate patch for {path!r}.")
            continue
        current = execute_tool("read_file", {"path": path})
        if not current.get("ok"):
            rejected.append(f"Could not read {path}: {current.get('error', 'read failed')}")
            continue
        if current["result"].count(old_text) != 1:
            rejected.append(f"Patch for {path} did not match exactly one current source block.")
            continue
        seen_paths.add(path)
        actions.append({
            "name": "update_file",
            "arguments": {
                "path": path,
                "old_text": old_text,
                "new_text": new_text,
                "replace_all": False,
            },
        })
    return actions, rejected

def debugger_node(state: AgentState):
    """Diagnose a failed test and prepare exact, approval-gated source diffs."""
    failure = state.get("debug_error", "The test command failed without diagnostic output.")
    if (
        state.get("repair_attempts", 0) + state.get("debug_attempts", 0)
        >= MAX_DEBUG_ATTEMPTS
    ):
        updates = {
            "debug_error": failure,
            "tool_purpose": "debug_failed",
            "pending_actions": [],
        }
        _persist_task_state(state, updates, "failed")
        return updates

    graph_context = _debug_graph_context(state, failure)
    response = _model([
        {"role": "system", "content": """You are RITZZ's test-failure debugger.
Return JSON only:
{"diagnosis":"short root cause","fixes":[{"path":"relative/file.py",
"old_text":"exact current source block","new_text":"replacement source block",
"reason":"why this fixes the failure"}]}
Use only minimal exact-text diffs. Do not invent file contents or request shell commands.
Return an empty fixes list when the evidence does not justify a safe repair."""},
        {"role": "user", "content": (
            f"Original request: {state['user_input']}\n"
            f"Test command: {state.get('test_command', '')}\n"
            f"Failure and traceback:\n{failure}\n\n"
            f"Relevant code and dependency context from the knowledge graph:\n{graph_context}\n\n"
            f"Previous diagnosis: {state.get('debug_diagnosis', '')}"
        )},
    ])
    try:
        proposal = _json_object(response.message.content)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        message = f"{failure}\nDebugger did not return valid JSON: {exc}"
        updates = {
            "debug_error": message,
            "debug_diagnosis": "No valid patch proposal was produced.",
            "tool_purpose": "debug_failed",
            "pending_actions": [],
        }
        _persist_task_state(state, updates, "failed")
        return updates

    diagnosis = str(proposal.get("diagnosis", "No root cause was provided."))
    fixes = proposal.get("fixes", [])
    actions, rejected = _validated_patch_actions(fixes if isinstance(fixes, list) else [])

    if not actions:
        details = "\n".join(rejected) if rejected else "The debugger proposed no safe changes."
        updates = {
            "debug_error": f"{failure}\nDiagnosis: {diagnosis}\n{details}",
            "debug_diagnosis": diagnosis,
            "tool_purpose": "debug_failed",
            "pending_actions": [],
        }
        _persist_task_state(state, updates, "failed")
        return updates
    tasks = [dict(task) for task in state.get("tasks", [])]
    changed_paths = [action["arguments"]["path"] for action in actions]
    _task_progress(tasks, changed_paths, "in_progress", retry=True)
    updates = {
        "pending_actions": actions,
        "tool_purpose": "debug_patch",
        "debug_attempts": state.get("debug_attempts", 0) + 1,
        "debug_diagnosis": diagnosis,
        "debug_error": failure,
        "debug_patch_applied": False,
        "tasks": tasks,
    }
    _persist_task_state(state, updates, "in_progress")
    return updates

def route_after_debugger(state):
    """Apply approved diffs, or finish clearly when no safe patch is available."""
    return "tools" if state.get("pending_actions") else "llm"

def verifier_node(state: AgentState):
    """Check generated Python and JSON, then prepare any files to write."""
    generated = state.get("generated_files", {})
    errors = []
    failed_paths = []
    for path, content in generated.items():
        suffix = path.lower().rsplit(".", 1)[-1] if "." in path else ""
        if suffix == "py":
            try:
                ast.parse(content, filename=path)
            except SyntaxError as exc:
                errors.append(f"{path}: line {exc.lineno}: {exc.msg}")
                failed_paths.append(path)
        elif suffix == "json":
            try:
                json.loads(content)
            except json.JSONDecodeError as exc:
                errors.append(f"{path}: JSON line {exc.lineno}: {exc.msg}")
                failed_paths.append(path)
        if not content.strip():
            errors.append(f"{path}: generated file is empty.")
            failed_paths.append(path)
    if errors:
        # Repair the files in the order they were generated, and only while a
        # file still has budget left. Keeping just one path here meant that a
        # run with two bad files repaired the same one forever and could never
        # verify, because the other file's error never went away.
        counts = dict(state.get("repair_counts", {}))
        ordered = list(dict.fromkeys(failed_paths))
        failed_path = next(
            (path for path in ordered if counts.get(path, 0) < MAX_REPAIRS), "",
        )
        tasks = [dict(task) for task in state.get("tasks", [])]
        _task_progress(tasks, ordered, "failed", "\n".join(errors))
        updates = {
            "verification_error": "\n".join(errors),
            "repair_file_path": failed_path,
            "pending_actions": [],
            "repair_attempts": state.get("repair_attempts", 0),
            "repair_counts": counts,
            "tasks": tasks,
        }
        _persist_task_state(state, updates, "failed")
        return updates
    actions = [
        {"name": "write_file", "arguments": {"path": path, "content": content}}
        for path, content in generated.items()
    ]
    history.record(state.get("session_id", "default"), "verification_passed", {"files": list(generated.keys())})
    updates = {
        "verification_error": "",
        "repair_file_path": "",
        "pending_actions": actions,
        "tool_purpose": "build_write",
    }
    _persist_task_state(state, updates, "in_progress")
    return updates

def route_after_verifier(state):
    """Repair failed files, write valid files, or stop after too many repairs."""
    if state.get("verification_error"):
        # The verifier leaves repair_file_path empty once every failing file
        # has used its repair budget.
        if not state.get("repair_file_path"):
            return END
        return "generator"
    return "tools"

def route_after_llm(state):
    """Choose whether to run tools, make a new plan, or finish the turn."""
    if (
        state.get("debug_error")
        and (state.get("tool_purpose") == "debug_failed"
             or state.get("repair_attempts", 0) + state.get("debug_attempts", 0)
             >= MAX_DEBUG_ATTEMPTS
             or (state.get("tool_purpose") == "debug_patch"
                 and (not state.get("debug_patch_applied")
                      or (state.get("test_result") or {}).get("approval_denied"))))
    ):
        return END
    if state.get("tool_calls") or state.get("pending_actions"):
        if state.get("tool_rounds", 0) >= MAX_TOOL_ROUNDS:
            return END
        return "tools"
    if state.get("build_active"):
        content = (state["messages"][-1].content or "").strip()
        if (
            content.startswith("[CONTINUE]")
            and state.get("repair_attempts", 0) < MAX_REPAIRS
            and state.get("repair_attempts", 0) + state.get("debug_attempts", 0)
            < MAX_DEBUG_ATTEMPTS
        ):
            return "planner"
    return END

graph = StateGraph(AgentState)
for name, node in [
    ("retrieve", retrieve_code_context), ("intent_router", intent_router),
    ("llm", llm_node), ("tools", tool_node),
    ("planner", planner_node), ("generator", generator_node), ("verifier", verifier_node),
    ("debugger", debugger_node), ("resume", resume_task_node),
]:
    graph.add_node(name, node)

graph.add_edge(START, "retrieve")
graph.add_edge("retrieve", "intent_router")
graph.add_conditional_edges("intent_router", route_from_intent, {
    "llm": "llm", "tools": "tools", "planner": "planner", "resume": "resume"
})
graph.add_conditional_edges("resume", route_after_resume, {
    "llm": "llm", "tools": "tools", "generator": "generator",
    "verifier": "verifier", "debugger": "debugger",
})
graph.add_conditional_edges("llm", route_after_llm, {
    "tools": "tools", "planner": "planner", END: END
})
graph.add_conditional_edges("tools", route_after_tools, {
    "llm": "llm", "generator": "generator", "debugger": "debugger"
})
graph.add_conditional_edges("debugger", route_after_debugger, {
    "tools": "tools", "llm": "llm"
})
graph.add_conditional_edges("planner", route_after_planner, {
    "tools": "tools", "generator": "generator"
})
graph.add_conditional_edges("generator", route_after_generator, {
    "generator": "generator", "verifier": "verifier"
})
graph.add_conditional_edges("verifier", route_after_verifier, {
    "generator": "generator", "tools": "tools", END: END
})
app = graph.compile()

SYSTEM_PROMPT = """You are RITZZ, a concise coding assistant working inside a
shared collaborative IDE. Use tools to inspect files when needed. Never claim an
operation succeeded unless its tool result confirms success. Explain what could not be
verified. For small quality or debug fixes, use update_file with exact old_text/new_text
diffs instead of rewriting files. Every existing-file write is reviewed as a unified diff
and requires explicit approval from a collaborator who can edit the workspace."""

def _initial_state(user_input, session_id):
    """Create the standard state required to start one LangGraph run."""
    return {
        "user_input": user_input,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_input},
        ],
        "tool_calls": [], "route": "llm", "pending_actions": [],
        "tool_purpose": "normal", "tool_results": [], "tasks": [],
        "files": [], "file_index": 0, "generated_files": {},
        "verification_error": "", "repair_attempts": 0, "repair_file_path": "",
        "build_active": False, "result": "", "session_id": session_id,
        "tool_rounds": 0, "plan": {}, "approval_denied": False,
        "test_command": "", "test_result": None, "test_summary": "Not run.",
        "debug_error": "", "debug_attempts": 0, "debug_diagnosis": "",
        "debug_patch_applied": False, "resume_mode": False,
    }

def _resume_state(task_id):
    """Rebuild LangGraph input from one persisted task ID."""
    saved = get_history().load_task_run(task_id)
    if not saved:
        return None
    state = saved["state"]
    user_input = state.get("user_input", "Resume the RITZZ task.")
    resumed = _initial_state(user_input, saved["run_id"])
    resumed.update(state)
    resumed["session_id"] = saved["run_id"]
    resumed["resume_mode"] = True
    resumed["route"] = "resume"
    resumed["tool_calls"] = []
    resumed["messages"] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_input},
    ]
    return resumed

def build_turn_state(user_input, session_id, resume_task_id=""):
    """Prepare graph input for a fresh request or for resuming a saved task."""
    if resume_task_id:
        state = _resume_state(resume_task_id)
        if state is None:
            raise LookupError(f"No saved task found for {resume_task_id}.")
        get_history().record(state["session_id"], "task_resumed",
                             {"task_id": resume_task_id})
        return state
    get_history().record(session_id, "user_request", {"text": user_input})
    return _initial_state(user_input, session_id)

def run_status_for(result):
    """Classify a finished run from recorded evidence, not from model claims."""
    tasks = result.get("tasks", [])
    statuses = {task.get("status") for task in tasks}
    if tasks and statuses == {"completed"}:
        return "completed"
    if result.get("verification_error") or result.get("debug_error") or "failed" in statuses:
        return "failed"
    return "in_progress"

def split_thinking(text):
    """Separate reasoning the model left in its reply from the reply itself.

    qwen3 sometimes writes its deliberation into the message body, closed by a
    </think> marker, even though the client asks for thinking to be disabled.
    Returned as (reasoning, answer) so a caller can show them apart instead of
    presenting thousands of words of deliberation as the answer.
    """
    text = (text or "").strip()
    if "</think>" not in text:
        return "", text
    reasoning, _, answer = text.rpartition("</think>")
    return reasoning.replace("<think>", "").strip(), answer.strip()

def _closing_text(result):
    """The raw content of the last message in a finished run."""
    messages = result.get("messages") or []
    if not messages:
        return ""
    last = messages[-1]
    return (getattr(last, "content", None) or (
        last.get("content") if isinstance(last, dict) else ""
    ) or "").strip()

def final_message(result):
    """Pull the assistant's closing text out of a finished run."""
    raw = _closing_text(result)
    reasoning, answer = split_thinking(raw)
    # An unanswered reply is better shown as its reasoning than as nothing.
    return answer or reasoning

def final_reasoning(result):
    """Reasoning the model left in its closing message, if it left any."""
    return split_thinking(_closing_text(result))[0]

def run_turn(user_input, session_id=None, resume_task_id=""):
    """Run one complete turn and return the final graph state."""
    session_id = session_id or str(uuid.uuid4())
    state = build_turn_state(user_input, session_id, resume_task_id)
    result = app.invoke(state, config={"recursion_limit": 60})
    _persist_task_state(result, run_status=run_status_for(result))
    return result

def stream_turn(user_input, session_id=None, resume_task_id=""):
    """Yield (node_name, state_update) pairs as the graph advances."""
    session_id = session_id or str(uuid.uuid4())
    state = build_turn_state(user_input, session_id, resume_task_id)
    merged = dict(state)
    for step in app.stream(state, config={"recursion_limit": 60}, stream_mode="updates"):
        for node_name, update in step.items():
            if isinstance(update, dict):
                merged.update(update)
            yield node_name, update
    _persist_task_state(merged, run_status=run_status_for(merged))
    yield "__end__", merged

def main():
    """Start the interactive RITZZ prompt."""
    print(f"RITZZ | model={MODEL} | workspace={project_root()}")
    print("Native Windows mode. Command runner has timeouts but is not an OS sandbox.")
    print(
        "Use `tasks` to list progress, `resume <task-id>` to continue, "
        "or ask to open the graph."
    )
    while True:
        try:
            user_input = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting RITZZ.")
            break
        if user_input.lower() in {"exit", "quit"}:
            break
        if not user_input:
            continue
        if user_input.lower() in {"tasks", "list tasks"}:
            print(json.dumps(get_history().list_tasks(), ensure_ascii=False, indent=2))
            continue
        resume_task_id = ""
        session_id = str(uuid.uuid4())
        if user_input.lower().startswith("resume "):
            resume_task_id = user_input.split(maxsplit=1)[1].strip()
        try:
            if resume_task_id:
                print(f"\nResuming task {resume_task_id} from saved progress.")
            result = run_turn(user_input, session_id, resume_task_id)
            session_id = result.get("session_id", session_id)
            tasks = result.get("tasks", [])
            if tasks:
                print("[TASK PROGRESS] " + json.dumps([
                    {
                        "id": task["id"], "name": task["name"],
                        "status": task["status"], "attempts": task["attempts"],
                    }
                    for task in tasks
                ], ensure_ascii=False))
            if result.get("verification_error"):
                print("\nRITZZ: Verification failed:\n" + result["verification_error"])
            elif result.get("debug_error"):
                print(
                    "\nRITZZ: Self-debugging stopped after "
                    f"{result.get('repair_attempts', 0)} repair attempt(s)."
                )
                print("\nTest outcome:\n" + result.get("test_summary", "Not available."))
                print("\nRITZZ:", final_message(result))
            else:
                print("\nRITZZ:", final_message(result))
            get_history().record(session_id, "turn_finished", {
                "generated_files": list(result.get("generated_files", {}).keys()),
                "verification_error": result.get("verification_error", "")
            })
        except LookupError as exc:
            print(f"\nRITZZ: {exc}")
        except Exception as exc:
            print(f"\n[ERROR] {type(exc).__name__}: {exc}")
            get_history().record(session_id, "agent_error", {"error": str(exc)})

if __name__ == "__main__":
    main()
