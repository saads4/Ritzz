# API reference

Base URL is `http://localhost:8000` in development, configurable in the
frontend through `NEXT_PUBLIC_RITZZ_API_URL`.

Authentication is an httpOnly cookie (`ritzz_session`, HS256 JWT). Scripts and
tests may send `Authorization: Bearer <token>` instead. **The cookie takes
precedence** when both are present. Browser requests must use
`credentials: "include"`; the allowed origins come from
`RITZZ_ALLOWED_ORIGINS`.

Errors are FastAPI's `{"detail": "..."}`. Validation failures return 422 with a
per-field list.

## Accounts

| Method | Path | Notes |
|---|---|---|
| `POST` | `/api/auth/signup` | `{email, name, password}` → 201, sets the cookie. 409 if taken. Honours `RITZZ_ALLOW_SIGNUP`. |
| `POST` | `/api/auth/login` | `{email, password}` → 200, sets the cookie. 401 says only "Incorrect email or password", so it cannot confirm an address. |
| `POST` | `/api/auth/logout` | 204, clears the cookie. |
| `GET` | `/api/auth/me` | The current user, or 401. |

Signing up or logging in also claims any pending invitations for that address.

## Workspaces

| Method | Path | Minimum role |
|---|---|---|
| `GET` | `/api/workspaces` | — (lists only your own) |
| `POST` | `/api/workspaces` | — (`{name, description?, template?}`) |
| `GET` | `/api/workspaces/{id}` | viewer |
| `PATCH` | `/api/workspaces/{id}` | admin |
| `DELETE` | `/api/workspaces/{id}` | owner |
| `GET` | `/api/workspaces/{id}/activity?limit=` | viewer |
| `GET` | `/api/workspaces/{id}/presence` | viewer |

A new workspace creates its working tree, its default branch, and seeds
`main.py` and `README.md` unless `template` says otherwise.

## Members

| Method | Path | Minimum role |
|---|---|---|
| `GET` | `/api/workspaces/{id}/members` | viewer |
| `POST` | `/api/workspaces/{id}/members` | admin — `{email, role}` |
| `PATCH` | `/api/workspaces/{id}/members/{user_id}` | admin — `{role}` |
| `DELETE` | `/api/workspaces/{id}/members/{user_id}` | admin, **or** yourself to leave |

Three rules the API enforces regardless of role:

- Nobody may grant a role above their own (403).
- The owner cannot be removed, and their role cannot be changed without first
  transferring ownership (409).
- Inviting an address with no account stores an invitation instead of failing,
  and the response says `{"status": "invited"}` rather than `"added"`.

## Files

All under `/api/workspaces/{id}/files`. **Paths are the node ids** — the tree is
read from disk, so a path is always current.

| Method | Path | Minimum role | Notes |
|---|---|---|---|
| `GET` | `` | viewer | `{tree, metadata, role}`; metadata carries last editor and size |
| `GET` | `/content?path=` | viewer | Prefers the live document; `live: true` when somebody has it open |
| `PUT` | `/content` | editor | `{path, content}` — merged through the shared document, then flushed |
| `POST` | `` | editor | `{path, type}` → 201, 409 if it exists |
| `PATCH` | `` | editor | `{path, new_path}` |
| `DELETE` | `?path=` | editor | Returns every path removed |

Any path that would leave the workspace returns 400. Absolute-looking paths
(`/etc/passwd`) are treated as workspace-relative rather than rejected;
traversal (`../`) and drive letters are refused outright.

## WebSockets

Both authenticate from the session cookie, or `?token=` when a cookie is not
available (the browser WebSocket API cannot set headers). Close codes:
`4401` unauthenticated · `4403` not a member · `4400` bad request.

### `/ws/workspace/{id}`

Workspace events as `{type, payload}` JSON frames.

Server → client:

| `type` | Payload |
|---|---|
| `presence.state` | `{you, members[], role}` — sent once on connect |
| `presence.join` / `presence.leave` | The connection and its user |
| `presence.update` | `{connection_id, user, path, cursor, selection}` |
| `tree.changed` | `{action, path, by, ...}` for created/renamed/deleted |
| `file.saved` | `{path, sha256, size, saved_at}` |
| `activity.new` | One activity-feed entry |
| `workspace.updated` / `workspace.deleted` / `members.changed` | Settings and membership changes |

Client → server: `presence.update` with `{path?, cursor?, selection?}`, and
`ping`.

### `/ws/doc/{id}?path=<path>`

Collaborative editing of one file. CRDT updates are base64 inside JSON.

| Direction | `type` | Meaning |
|---|---|---|
| → client | `sync` | `{update, path, can_edit}` — full state on connect |
| → client | `update` | `{update, actor, reason}` — another editor's or an agent's change |
| → client | `rejected` | The sender's role is read-only |
| ← client | `update` | `{update}` — a local CRDT update |
| ← client | `state` | `{state}` — a reconnecting client's state vector; the server replies with only what is missing |
| ← client | `save` | Flush to disk now |

This is deliberately not the y-websocket binary protocol. Yjs state vectors
give the same "send only what is missing" behaviour, and keeping the framing
explicit avoids depending on its varint encoding.

## Health

`GET /health` → `{ok, service, database, model, workspaces_dir}`. Useful for
confirming which database and model a running instance picked up.

## RITZZ agent

All under `/api/workspaces/{id}/agent`.

| Method | Path | Minimum role | Notes |
|---|---|---|---|
| `GET` | `/sessions` | viewer | Shared sessions, plus your own private ones |
| `POST` | `/sessions` | viewer | `{title?, visibility?}` — `shared` (default) or `private` |
| `GET` | `/sessions/{sid}` | viewer | `{session, messages[], tasks[], approvals[], running}` |
| `PATCH` | `/sessions/{sid}` | author, else admin | Rename, or change visibility |
| `DELETE` | `/sessions/{sid}` | author, else admin | 409 while a run is in flight |
| `POST` | `/sessions/{sid}/messages` | viewer | `{message, resume_task_id?}` → **202** and the run descriptor; 409 if the session is already running |
| `POST` | `/sessions/{sid}/cancel` | viewer | Stops at the next approval point |
| `GET` | `/sessions/{sid}/stream` | viewer | Server-Sent Events for this session's runs |
| `GET` | `/approvals?pending_only=` | viewer | Changes awaiting a decision |
| `POST` | `/approvals/{aid}` | **editor** | `{approved, note?}`; 409 once decided |
| `GET` | `/insight/graph` | viewer | AST knowledge graph nodes and edges |
| `GET` | `/insight/patches` | viewer | The harness's own patch history and rollback ids |

A viewer may converse with RITZZ — the harness denies it any write or command
for that role — but may not approve a change, because approving one is an edit.

### The event stream

`GET /sessions/{sid}/stream` is `text/event-stream`. Subscribe **before**
posting the message: subscriptions belong to the session, so a stream opened
first receives the run from its first event. Comment frames (`: keep-alive`)
arrive every 20s. Every frame is also stored as an `agent_messages` row, so a
reload replays the transcript and the stream only carries what is new.

| `kind` | Meaning |
|---|---|
| `run.started` | The run began; `synced_files` lists the documents flushed to disk first |
| `context` | Retrieval and indexing progress |
| `reasoning` | Which route the agent took |
| `plan` | The implementation plan, its files and its tasks |
| `generate` / `verify` | A file was generated; syntax verification passed or failed |
| `tool` | One tool call: `{tool, ok, path, arguments, stdout, stderr, returncode, error}` |
| `patch` | A proposed change, with its unified `diff` and graph impact |
| `approval.requested` | `{approval_id, path, diff, additions, deletions, reason}` |
| `approval.resolved` | `{approval_id, approved}` |
| `tasks` | Task states, derived from tool and test results |
| `debug` | A diagnosis of a failing test |
| `result` | `test_summary`, `verification_error`, `debug_error` |
| `message` | The closing assistant turn |
| `error` | Something failed; the run says so rather than claiming success |
| `run.finished` | `{status}` — `completed`, `failed`, `in_progress` or `cancelled` |

## Version control

All under `/api/workspaces/{id}/vcs`. Every call flushes the live documents
first, so a commit records what people have actually typed.

| Method | Path | Minimum role | Notes |
|---|---|---|---|
| `GET` | `/status?branch=` | viewer | `{branch, head, added, modified, deleted, clean, branches}` |
| `GET` | `/diff?path=&branch=` | viewer | Unified diff of one path against the branch head |
| `GET` | `/commits?branch=&limit=` | viewer | History, newest first |
| `GET` | `/commits/{id}` | viewer | One commit with a per-file diff against its parent |
| `POST` | `/commits` | editor | `{message, branch?}` → 201; 409 when nothing changed |
| `GET` | `/branches` | viewer | `{current, branches[]}` |
| `POST` | `/branches` | editor | `{name, from_branch?}` → 201; 409 if it exists |
| `POST` | `/branches/{branch}/checkout` | editor | 409 while the tree is dirty, so no work is discarded |

Commits are snapshots of every text file, stored as blobs addressed by content
hash. A checkout writes through the shared documents, so open editors converge
instead of being overwritten behind their backs.

## Not yet implemented

Merging one branch into another: `MergeRequest` is defined in `schemas.py` but
has no route. Workspace chat (`chat_messages`) and code comments
(`code_comments`) have tables but no endpoints.
