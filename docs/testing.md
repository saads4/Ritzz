# Testing

```powershell
python -m pytest          # everything, from the repository root
python -m pytest server/tests    # service only
python -m pytest Harness/tests   # agent only
npm run lint
npx tsc --noEmit
```

`pytest.ini` sets both test paths, and `Harness/conftest.py` pins the agent
tests to their own folder, so one command from the root runs the whole suite
regardless of where it is started.

## Current result

**75 passed** — 17 service, 58 agent. Python 3.13.9 on Windows 11, SQLite.

```
server/tests/test_api.py .....
server/tests/test_agent_api.py .......
server/tests/test_realtime.py .....
Harness/tests/test_codebase.py ...
Harness/tests/test_quality.py ........
Harness/tests/test_tool_batch.py ..................
Harness/tests/test_routing.py ...........
Harness/tests/test_repair_loop.py ......
Harness/tests/test_text_tool_call.py ............
75 passed in 5.67s
```

The four newer agent files pin behaviour that end-to-end runs found broken.
Each covers a defect that was observed in a real run, not a hypothetical:

| File | Pins |
|---|---|
| [`test_tool_batch.py`](../Harness/tests/test_tool_batch.py) | Repeated calls in one round collapse to one; write results are judged per file, so a redundant refusal does not cancel the test run; a run that wrote nothing says so; reasoning left in a reply is split off the answer; tool arguments are validated before the call; the suite is detected under the bound workspace, never the server's CWD; a test run the model asked for is reported with its real outcome |
| [`test_routing.py`](../Harness/tests/test_routing.py) | JSON is extracted by balanced braces, so a quoted example cannot swallow the real object; a request to change or fix code reaches the planner even when the classifier's answer is unreadable; a question is still answered rather than acted on |
| [`test_repair_loop.py`](../Harness/tests/test_repair_loop.py) | A build with two bad files converges: failing files are repaired in order, each with its own budget, and the run ends only when every one is exhausted |
| [`test_text_tool_call.py`](../Harness/tests/test_text_tool_call.py) | A call the model typed out is taken up only when the whole reply is one valid JSON object naming a known tool; prose mentioning a call, an unknown tool, bad or missing arguments and malformed JSON are all ignored |

## What the service tests cover

[`server/tests/test_api.py`](../server/tests/test_api.py)

| Test | Asserts |
|---|---|
| `test_signup_login_and_session` | Signup, cookie session, `/me`; duplicate email → 409; a wrong password returns only "Incorrect email or password", so the response cannot confirm an address |
| `test_workspace_creation_seeds_a_working_tree` | A new workspace has an owner and seeded, runnable files on disk |
| `test_members_roles_and_agent_permission_boundary` | The full role matrix (below) |
| `test_file_lifecycle_and_path_safety` | Create, save, read, rename, delete; 409 on collision; path escapes rejected |
| `test_activity_feed_records_contributions` | Every change is attributed to the right person |

[`server/tests/test_agent_api.py`](../server/tests/test_agent_api.py)

The LangGraph run needs a local model and minutes of wall clock, so these
replace the graph with a stand-in that calls the **real** runtime hooks —
`emit`, `request_approval` and the file tools — against a real workspace. What
they cover is the integration this service owns.

| Test | Asserts |
|---|---|
| `test_agent_sessions_are_listed_shared_or_private` | A shared session is the workspace's; a private one is its author's, and opening someone else's is 403 |
| `test_a_run_streams_events_and_persists_its_transcript` | Emitted events become `agent_messages` rows in order, and the session returns to `idle` |
| `test_an_approved_write_reaches_the_shared_document` | The diff is offered for review, and once approved the new bytes are in the **live document**, not only on disk |
| `test_a_rejected_change_writes_nothing` | A rejection leaves the file byte-identical, and the same approval cannot be decided twice (409) |
| `test_a_viewer_cannot_approve_a_change` | Approving is an edit, so a read-only member gets 403 |
| `test_version_control_round_trip` | Status, commit, empty-commit 409, diff, branch, dirty-tree checkout 409, checkout, commit detail, history |
| `test_a_viewer_cannot_commit` | Source control enforces the same roles as the file API |

[`server/tests/test_realtime.py`](../server/tests/test_realtime.py)

| Test | Asserts |
|---|---|
| `test_presence_shows_who_is_editing_which_file` | Join, cursor/file updates, leave; the REST presence list agrees with the socket |
| `test_simultaneous_edits_merge_without_overwriting` | **The central claim** — see below |
| `test_viewers_cannot_edit_a_shared_document` | A viewer gets `can_edit: false`, has an update rejected, and the file is unchanged |
| `test_non_members_are_refused_both_sockets` | Both sockets close with `4403` for a non-member |
| `test_server_side_writes_keep_non_ascii_text_intact` | A save round-trips text above U+007F unchanged — see below |

### The non-ASCII regression

A Yrs text counts **UTF-8 bytes**; Python counts characters. While the two were
mixed in `_changed_region`, saving over the starter `main.py` — whose docstring
contains an em dash — left stray characters behind, and other inputs truncated
the file. The test writes five payloads, including an em dash, accented letters
and an emoji, and asserts each round-trips byte-for-byte.

### The concurrent-edit test

This is the one that matters most, because last-write-wins is the bug the whole
collaboration layer exists to fix. Two clients build replicas of the same file,
then each edit it **without seeing the other's change**:

- Ada inserts a docstring at the top.
- Ben appends a function at the bottom.

Both updates go to the server, and the test asserts that all three of
`"""Top of file."""`, `def middle():` and `def tail():` are present, that both
clients converge on byte-identical text, and that the **merged** text is what a
subsequent read returns — not either client's private copy.

The same `apply_server_text` path was separately exercised with a simulated
agent patch landing on top of two concurrent edits; all three changes survived
and both replicas converged.

### The role matrix

Checked end to end in one test:

| Attempt | Expected |
|---|---|
| Non-member reads the file tree | 403 |
| Viewer reads the tree | 200 |
| Viewer saves a file | 403, naming the role |
| Editor saves a file | 200 |
| Editor invites a member | 403 |
| Editor promoted to admin, then invites | 201 |
| Anyone removes the owner | 409 |
| Admin grants `owner` | 403 |

The same test then calls `permission.check` directly under
`runtime.bind(actor=…)` and asserts the agent reaches the **same verdict** for
the same roles — `deny` for a viewer's write, `ask` for an editor's. That is the
check that RITZZ cannot be used to get around the IDE's own permissions.

## What the agent tests cover

[`Harness/tests/test_codebase.py`](../Harness/tests/test_codebase.py) — AST
entities and relationships, incremental re-embedding of only changed files,
persisted index state, and graph refresh plus visualisation working **without**
embeddings.

[`Harness/tests/test_quality.py`](../Harness/tests/test_quality.py) — analyzer
output normalisation, approval gating, diff approval and rejection, rollback,
the overwrite guard, CRLF preservation, graph refresh after an applied patch,
task persistence, resumption through the real LangGraph, and routing a failing
test run to the debugger.

Four of these were updated during the integration, because the seams they hook
moved: approvals now go through `runtime.request_approval`, and the knowledge
base and history store are reached through `get_codebase()` / `get_history()`
rather than module globals. The behaviour asserted is unchanged.

## Manual verification

Run against a live `uvicorn` process rather than the test client:

| Check | Result |
|---|---|
| `GET /health` | Reports SQLite, `qwen3:4b`, workspace directory |
| Signup over real HTTP with a cookie jar | 201, cookie set |
| Workspace creation | 201, tree materialised under `data/workspaces/<id>/` |
| `GET /api/auth/me` with only the cookie | Correct user |
| Path containment, directly against the store | `../`, `..\`, `src/../../` and drive letters refused; `/etc/passwd` coerced to workspace-relative |

## The browser pass

Two Chromium contexts against the running pair of servers, driving the real UI:
sign up, create a workspace, open a file, type, invite a second person, have
them open the same file, and watch both directions converge. It also commits
through the source-control panel and reloads to confirm the document survives.

| Checked | Result |
|---|---|
| The IDE shell: explorer, tabs, editor, console, terminal, source control, RITZZ panel, Run, Invite | all present |
| Typing in one window reaches the other, both ways | both edits survive, no overwrite |
| Collaborator avatars, "who else is in this file", a remote caret | shown |
| Source control lists changes, commits, shows history | yes |
| The shared document after a browser refresh | intact |
| Uncaught page errors | none |

## The agent pass

Driven through the HTTP API against the real LangGraph harness and a local
`qwen3:4b`, with the SSE stream consumed and approvals answered as a reviewer
would: the run flushes a collaborator's unsaved CRDT text to disk before it
reads anything, inspects the project with real tools, and its answer reflects
that unsaved text.

On CPU-only Ollama a single turn takes roughly ten minutes, so this is a manual
pass rather than part of `pytest`.

## Not yet covered

No component tests for the frontend; it is checked with `npm run lint`,
`npx tsc --noEmit` and the browser pass above. Branch merging has no route and
so no test.
