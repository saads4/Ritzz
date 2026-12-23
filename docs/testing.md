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

**20 passed** — 9 service, 11 agent. Last run on the commit that added this
document, Python 3.13.9 on Windows 11, SQLite.

```
server/tests/test_api.py .....                    [ 25%]
server/tests/test_realtime.py ....                [ 45%]
Harness/tests/test_codebase.py ...                [ 60%]
Harness/tests/test_quality.py ........            [100%]
20 passed in 7.19s
```

## What the service tests cover

[`server/tests/test_api.py`](../server/tests/test_api.py)

| Test | Asserts |
|---|---|
| `test_signup_login_and_session` | Signup, cookie session, `/me`; duplicate email → 409; a wrong password returns only "Incorrect email or password", so the response cannot confirm an address |
| `test_workspace_creation_seeds_a_working_tree` | A new workspace has an owner and seeded, runnable files on disk |
| `test_members_roles_and_agent_permission_boundary` | The full role matrix (below) |
| `test_file_lifecycle_and_path_safety` | Create, save, read, rename, delete; 409 on collision; path escapes rejected |
| `test_activity_feed_records_contributions` | Every change is attributed to the right person |

[`server/tests/test_realtime.py`](../server/tests/test_realtime.py)

| Test | Asserts |
|---|---|
| `test_presence_shows_who_is_editing_which_file` | Join, cursor/file updates, leave; the REST presence list agrees with the socket |
| `test_simultaneous_edits_merge_without_overwriting` | **The central claim** — see below |
| `test_viewers_cannot_edit_a_shared_document` | A viewer gets `can_edit: false`, has an update rejected, and the file is unchanged |
| `test_non_members_are_refused_both_sockets` | Both sockets close with `4403` for a non-member |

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

## Not yet covered

No tests exist yet for agent sessions, approval round-trips, version control or
project-intelligence endpoints — those routers are still being built. The
frontend has no component tests; it is checked with `npm run lint` and
`npx tsc --noEmit`.

A full multi-user browser pass (two signed-in windows editing one file) is
planned for when the collaborative frontend lands, to confirm in a real browser
what the socket tests assert at the protocol level.
