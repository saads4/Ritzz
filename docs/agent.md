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
concurrently and keeps writes and commands sequential. Identical calls in one
round are collapsed to a single execution, with a note in the transcript, so a
model that repeats itself does not have its first write refused as a duplicate
and then counted as a failure.

The classifier is a small model returning JSON, so two things guard it. JSON is
extracted by scanning for balanced braces rather than a greedy match, because a
reply that quotes an example call used to swallow the real object and fail to
parse. When the answer still cannot be read, the parse error is reported in the
transcript instead of silently becoming a chat reply, and `_forced_route` sends
a request that plainly asks for a change -- create, fix, debug, run the tests --
to the planner anyway. A request phrased as a question is always left to the
classifier, so "explain how I would fix this" still answers rather than edits.

Models that have not been trained for tool use sometimes reply with the JSON
for a call instead of making one, which would end the turn with the work only
described. `_text_tool_call` takes such a reply up only when the whole reply is
one JSON object naming a known tool whose arguments validate; it is then queued
as a pending action and announced as what it is. Prose that merely mentions a
call is ignored, and the action still goes through preview, diff and approval,
so nothing reaches disk unreviewed.

### Planning, generation, verification

The planner returns a project summary, files, tasks with dependencies,
inspections and a test command. Each task gets a stable id and starts
`pending`. The generator writes one file at a time; the verifier checks Python
and JSON syntax and then proposes writes.

**Progress comes from evidence, not from the model.** `_task_status_for_write`
derives task status from actual write results and test outcomes. The completion
reviewer is told to treat `test_summary` and `debug_error` as authoritative and
never to claim a file was written unless a tool result proves it. When no test
suite exists, the outcome says so rather than reporting success; when nothing
was written, it says that instead of reporting a write failure.

Write results are judged per target file. A file that was written and then hit
by a redundant second call -- refused because it now exists -- still counts as
written, and the tests still run.

Each failing file carries its own repair budget. The verifier reports every
file that failed, repairs them in generation order, and gives each
`MAX_REPAIRS` attempts; the run stops only once every failing file has used its
own budget. Keeping a single failed path meant a build with two bad files
repaired one of them forever while the other error never cleared.

Generated content is stripped of reasoning the model left in its reply before
it is written, since deliberation in a `.py` file is a syntax error the repair
loop cannot talk its way out of. The same split keeps that reasoning in the
thinking lane of the transcript rather than presenting it as the answer.

The suite to run is detected under the workspace the run is bound to, never the
server's working directory: one process serves many workspaces, and a
cwd-relative search can find another project's tests, including the service's
own. A test run the model requested itself is reported with its real outcome,
and a failing one routes the turn into the debugger.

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

[`server/agentcore/runner.py`](../server/agentcore/runner.py) is the only place
that binding happens. One run of one session:

1. **Flush first.** Every open shared document is written to disk before the
   agent reads anything, so it can never plan against text a collaborator has
   typed but not saved. The paths flushed are reported on the `run.started`
   event.
2. **Run on a thread.** The harness is synchronous; `stream_turn` is iterated
   on a worker thread bound to that workspace, emitter, approver and actor.
3. **Publish every step.** Each `emit` call and each finished graph node
   becomes an event: stored as an `agent_messages` row and pushed to the
   session's subscribers, which the SSE endpoint drains. Subscriptions belong
   to the session, not the run, so a panel that opens its stream before sending
   the message still sees the run from its first event.
4. **Park on approval.** `request_approval` writes an `approval_requests` row
   and blocks the worker thread on a `threading.Event` until a collaborator
   decides over HTTP, or `RITZZ_APPROVAL_TIMEOUT` expires and the request is
   marked `expired`. A decision made after the run has gone is recorded and the
   response says it was not applied.
5. **Sync what changed.** After the tools node, each tool result that actually
   succeeded is matched to its path and the new bytes are merged into the live
   document with `apply_server_text`, then flushed. Open editors converge; they
   are not overwritten. Results are tracked by position in the run's growing
   `tool_results` list, so nothing is reported or synced twice.
6. **Report the outcome.** Task states, test summary, verification and
   debugging errors come from the run's own state — `run_status_for` reads
   recorded evidence, never the model's claims.

Only `editor` and above may approve. A `viewer` can still converse with RITZZ,
because `permission.check` denies that role every write and command anyway.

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
| `RITZZ_APPROVAL_TIMEOUT` | `900` | Seconds a run waits for a review |

`RITZZ_DATABASE_URL` is shared with the service. Pointed at SQLite it is not a
PostgreSQL URL, so the harness's own history falls back to its workspace-local
JSON file and says so once at startup; task plans and patch history still
work.

## Limits

- The AST graph indexes **Python only**. Other languages can be edited by
  tools but are not represented in the graph.
- Semantic retrieval needs a working Ollama embedding model; graph operations
  do not.
- The command runner is not an OS sandbox.
- Tool arguments are validated against `TOOL_SCHEMA` before a call, so a wrong
  or missing parameter returns advice naming the accepted ones instead of a
  `TypeError` the model cannot act on. A tool that declares no required
  parameters cannot be checked for a missing one, and the error surfaces from
  the tool itself.
- A small model may still decline to use tools at all, or carry out the steps
  of a request in the wrong order -- patching a file before running the tests
  that were supposed to show the failure. The graph reports what was actually
  executed; it does not script the model's plan.
- A run is bounded by `MAX_TOOL_ROUNDS`, `MAX_REPAIRS` and
  `MAX_DEBUG_ATTEMPTS`; past those it stops and reports what is unresolved
  rather than continuing.
- On a small local model such as `qwen3:4b`, one turn takes minutes. The panel
  streams each step as it happens for exactly that reason.
