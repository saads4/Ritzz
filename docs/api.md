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

## Not yet implemented

Agent sessions, approvals, version control and project-intelligence endpoints
are designed in the schema but their routers are still being built. See the
status table in the [README](../README.md).
