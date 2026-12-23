# RITZZ — the agent

RITZZ is a LangGraph agent with approval-gated tools, an AST knowledge graph,
RAG retrieval, task planning, self-debugging and patch history. It lives in
[`Harness/`](../Harness) and runs two ways from the same code: as a CLI
(`python agents.py`) and as the intelligence layer inside RITZZ Core.

## The graph

`Harness/agents.py` compiles one `StateGraph`. Nodes return partial updates to
`AgentState`; conditional edges decide what runs next.

```
START → retrieve → intent_router
                     ├─ llm ........ answer, or request tools
                     ├─ tools ...... one explicit user-requested action
                     ├─ planner .... build a file and task plan
                     └─ resume ..... continue a saved run at its next safe stage

planner → [inspection tools] → generator ⇄ verifier
verifier → [approval-gated writes] → tests
failing tests → debugger → [approval-gated patch] → tests
                                                  └→ completion reviewer
```

### Retrieval and routing

Every turn starts at `retrieve`: refresh changed Python files, search ChromaDB
for relevant chunks, and add connected graph entities. That context goes into
the conversation before anything reasons about the request.

`intent_router` picks one of four routes. Tool requests are checked by
`permission.check` and run by `tool_node`, which runs read-only inspections
concurrently and keeps writes and commands sequential.

### Planning, generation, verification

The planner returns a project summary, files, tasks with dependencies,
inspections and a test command. Each task gets a stable id and starts
`pending`. The generator writes one file at a time; the verifier checks Python
and JSON syntax and then proposes writes.

**Progress comes from evidence, not from the model.** `_task_status_for_write`
derives task status from actual write results and test outcomes. The completion
reviewer is told to treat `test_summary` and `debug_error` as authoritative and
never to claim a file was written unless a tool result proves it. When no test
suite exists, the outcome says so rather than reporting success.

### Self-debugging

A failed test run hands the debugger the captured output plus code and
dependency context from RAG and the graph. It may propose minimal exact-text
patches, which go through the same diff, permission, approval and write path as
any other edit. `_validated_patch_actions` discards any patch whose `old_text`
does not match exactly one block of the current file. Attempts are bounded by
`MAX_DEBUG_ATTEMPTS`.

## Running inside the service

The harness was originally a single-workspace CLI: it read its project root
from `Path.cwd()` and talked to the operator through `print`/`input`. Both are
now per-run settings held in `contextvars` by
[`Harness/runtime.py`](../Harness/runtime.py), each defaulting to the old CLI
behaviour:

| Hook | CLI default | Inside the service |
|---|---|---|
| `project_root()` | process CWD | that request's workspace directory |
| `emit(kind, …)` | prints `[KIND] message` | streamed to the session's subscribers |
| `request_approval(…)` | `input("Allow? [y/N]")` | an `approval_requests` row a collaborator resolves |
| `current_actor()` | the local operator, as owner | the signed-in member and their role |

`runtime.bind(root=…, emitter=…, approver=…, actor=…)` wraps one run.
`get_codebase()` and `get_history()` cache per workspace root, and worker
threads receive a copied context — a fresh thread would otherwise start with
none and fall back to the CWD.

## Tools

Registered in `Harness/tools.py` (`TOOL_MAP` / `TOOL_SCHEMA`):

**Read-only** (may run concurrently) — `read_file`, `list_file`,
`project_tree`, `check_python_syntax`, `check_dependencies`,
`list_file_changes`, `list_task_progress`

**Changing or executing** (sequential, approval-gated) — `write_file`,
`generate_file`, `update_file`, `delete_file`, `create_directory`,
`run_tests`, `analyze_code_quality`, `rollback_file_change`, `run_command`,
`install_dependencies`

**Visualisation** — `visualize_knowledge_graph`

Every path is resolved by `_safe_path` against the active workspace, so a tool
cannot reach outside it.

## Permissions

`Harness/permission.py` is the single gate. In order:

1. **Role** — anything beyond the read-only set is denied outright for a
   `viewer`, before the per-tool policy is consulted.
2. **Path containment** — writes outside the workspace are denied.
3. **Command policy** — a deny list (`format`, `diskpart`, `rm`, `git push`,
   `curl`, …), an allow list of recognised read-only commands, and *ask* for
   everything else, including any command with chaining, redirection or command
   substitution.

Approval is required for file writes, deletes, rollbacks, `run_tests` and
quality analysis.

> The command runner (`commandlinesandbox.py`) uses native PowerShell with
> timeouts. It is **not** an OS sandbox: an approved command runs with the
> server user's privileges. Untrusted *program* execution belongs in the
> Docker executor instead.

## Diffs, approval and rollback

Before any write, RITZZ builds a unified diff and asks for approval per file.
The approval captures a SHA-256 of the reviewed content, rechecked at write
time, so an edit that lands during review is **rejected rather than
overwritten**. Exact-text updates preserve Windows line endings.

Applied and rejected patches are recorded with ids. `list_file_changes` shows
recent changes; `rollback_file_change` restores one, also under approval, and
only if the file still matches that patch's result.

## Knowledge graph and RAG

`Harness/codebase.py` scans Python source under the workspace root, skipping
VCS folders, virtualenvs, dependency and cache directories, build output and
the `.ritzz`/`.forge` index itself.

The AST visitor records files, modules, classes, functions and methods with
imports, inheritance, calls and source locations. Edges are `CONTAINS`,
`CALLS`, `IMPORTS`, `INHERITS` and `DEPENDS_ON`. Large definitions are split at
statement boundaries so a chunk keeps its signature.

Retrieval finds semantic matches in ChromaDB, then walks nearby graph entities
and includes their relationships. After a successful patch the AST graph is
refreshed immediately and vectors are re-embedded; if embedding fails, the
refreshed graph is kept and the limitation reported.

**Graph-only operation is supported.** `refresh_graph()` needs no embeddings,
so dependency impact and the graph viewer still work when Ollama's embedding
model is unavailable — which matters, because `nomic-embed-text` is a separate
pull from the chat model.

## Task persistence and resumption

Each task stores an id, name, description, dependencies, affected files,
status, retry count and last failure. `_persist_task_state` saves a compact
snapshot after each stage so an interrupted run resumes at its next safe stage
rather than restarting.

In the CLI: `tasks` lists progress, `resume <task-id>` continues. The service
uses the same `build_turn_state` / `run_turn` / `stream_turn` entry points.

## Code quality

`analyze_code_quality` runs whichever of Ruff, Pylint, Mypy, Bandit and Radon
are installed, normalising every finding to analyzer, severity, rule, file,
line, message and suggested fix. Findings are enriched with related code
context from RAG and the graph before the model proposes a fix. Analysis needs
approval because analyzers execute project code.

## Configuration

`RITZZ_*` is preferred; the original `FORGE_*` spellings are still accepted.

| Variable | Default | Purpose |
|---|---|---|
| `RITZZ_MODEL` | `qwen3:4b` | Ollama chat model |
| `RITZZ_EMBED_MODEL` | `nomic-embed-text` | Ollama embedding model |
| `RITZZ_DATABASE_URL` | unset | PostgreSQL for history; JSON fallback when unset |
| `RITZZ_CODEBASE_PATH` | `<workspace>/.ritzz/codebase` | Graph and vector index |
| `RITZZ_CHROMA_PATH` | `<workspace>/.ritzz/chroma` | Event history index |

## Limits

- The AST graph indexes **Python only**. Other languages can be edited by
  tools but are not represented in the graph.
- Semantic retrieval needs a working Ollama embedding model; graph operations
  do not.
- The command runner is not an OS sandbox.
