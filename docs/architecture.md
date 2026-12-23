# Architecture

RITZZ is one frontend, one backend service, and one database. The agent is the
backend's intelligence layer rather than a separate product behind an API, so
there is no second source of truth for files, permissions, or history.

```
┌──────────────────────────────────────────────────────────────┐
│  Next.js 16 · :3000                                          │
│  Editor shell (Monaco, tabs, explorer, terminal, preview)    │
│  RITZZ chat · diff review · presence · graph · VCS panels    │
└───────────────┬──────────────────────────────────────────────┘
                │  REST (cookie session)  +  two WebSockets
┌───────────────▼──────────────────────────────────────────────┐
│  RITZZ Core · FastAPI/uvicorn · :8000                        │
│                                                              │
│  routers/     auth · workspaces · files · sockets            │
│  realtime/    hub (presence, events) · collab (CRDT docs)    │
│  workspaces/  working tree, path containment, file locks     │
│  deps.py      one role → permission mapping                  │
│  harness_bridge.py ──┐                                       │
└──────────────────────┼───────────────────────────────────────┘
                       │ imports (not copied, not moved)
             ┌─────────▼──────────┐
             │  Harness/          │  LangGraph agent, still a CLI
             │  agents · tools    │
             │  codebase · quality│
             │  permission·history│
             └─────────┬──────────┘
                       │
   ┌───────────────────┼────────────────┬──────────────┐
   ▼                   ▼                ▼              ▼
 SQLite/Postgres    ChromaDB        Ollama         executor
 (one database)   (per workspace)  (qwen3:4b)    (Docker sandbox)
```

## Why this shape

**One service, not several.** Workspaces, files, permissions, collaboration and
the agent all share the same process and the same database. Splitting them
would mean duplicating the permission model, which is the one thing that must
never disagree with itself.

**The harness stays a separate project.** `server/harness_bridge.py` puts
`Harness/` on the import path. Nothing was moved or copied, so the agent still
runs standalone with `python agents.py`, and the original project remains
recoverable.

**Permissions live in one place.** A workspace role becomes an HTTP decision in
`server/deps.py` and a tool decision in `Harness/permission.py`. Both read the
same role, so a viewer cannot use RITZZ to do what the IDE already refuses
them. See [collaboration.md](collaboration.md).

**Agent writes go through the CRDT.** An approved patch is applied to the same
shared document the editors are bound to, not written behind their backs. This
is what makes the agent feel part of the editor rather than a process that
occasionally overwrites files. See [collaboration.md](collaboration.md).

## Request paths

| Path | Transport | Carries |
|---|---|---|
| `/api/**` | REST, cookie session | Accounts, workspaces, members, files, activity |
| `/ws/workspace/{id}` | WebSocket, JSON | Presence, cursors, tree changes, chat, agent events |
| `/ws/doc/{id}?path=` | WebSocket, JSON + base64 | CRDT updates for one file |

Two sockets rather than one: document editing is a stream of CRDT updates with
its own lifecycle, while everything else is UI messaging. Keeping them apart
means a busy file cannot delay a presence update, and a reconnecting editor
re-syncs one document instead of the whole workspace.

## Per-workspace isolation

One process serves many workspaces, so nothing about a workspace may be
process-global. `Harness/runtime.py` holds the active workspace root, event
emitter, approval gateway and actor identity in `contextvars`, each defaulting
to the original CLI behaviour. The knowledge base and history store are cached
per workspace root. Worker threads receive a copied context, because a new
thread would otherwise start with none.

## Storage layout

```
data/                      git-ignored
  ritzz.db                 SQLite database (default)
  .session_key             generated dev signing key
  workspaces/<id>/         one working tree per workspace
    .ritzz/                that workspace's AST graph + Chroma index
```

Files on disk are authoritative. The database holds metadata, the CRDT update
log, and version history. A bookkeeping failure can never lose a saved file.
