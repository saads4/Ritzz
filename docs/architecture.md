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
│  routers/     auth · workspaces · files · agent · vcs ·      │
│               sockets                                        │
│  realtime/    hub (presence, events) · collab (CRDT docs)    │
│  agentcore/   runner: binds the harness to one workspace     │
│  vcs/         commits, branches, blobs, diffs                │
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

## The frontend shell

`src/app/workspace/[id]/page.tsx` owns the IDE layout and holds the state the
panels share: the open tabs, the active file, presence, and a snapshot of the
agent's current run.

```
top bar      workspace switcher · branch · collaborators · RITZZ state ·
             search · notifications · account
activity     explorer · source control · search · knowledge graph ·
rail         diagnostics · workspace settings     (one side panel at a time)
centre       tabs · breadcrumbs · Monaco (CRDT-bound) · console/terminal
             drawer · status bar
right        RitzzPanel — console, timeline, tasks, signal monitor, diffs
```

Design tokens live in `src/app/globals.css` as CSS custom properties, so the
panels inherit one palette rather than carrying their own colours. Components
worth knowing:

| Component | Role |
| --- | --- |
| `RitzzCore.tsx` | The emblem, and the six-state indicator derived from run events |
| `SignalMonitor.tsx` | Per-channel tick view of the real event stream |
| `KnowledgeGraph.tsx` | Zoom/pan/filter over the AST graph; double-click opens the file |
| `DiagnosticsPanel.tsx` | Tests, verification, faults, working tree — session facts only |
| `SearchPanel.tsx` | File-name filter, plus an opt-in content search |

Nothing in these panels invents data: each reads the current session's events
or a backend endpoint, and says so plainly when it has nothing to show.

## Request paths

| Path | Transport | Carries |
|---|---|---|
| `/api/**` | REST, cookie session | Accounts, workspaces, members, files, activity, agent, version control |
| `/ws/workspace/{id}` | WebSocket, JSON | Presence, cursors, tree changes, agent notices |
| `/ws/doc/{id}?path=` | WebSocket, JSON + base64 | CRDT updates for one file |
| `/api/…/agent/sessions/{id}/stream` | Server-Sent Events | One agent session's run |

Three transports, because they carry different things. Editing is a stream of
CRDT updates with its own lifecycle. Presence is small UI messaging that must
not queue behind a busy file. An agent run is one-way, long-lived, and needs to
survive a reconnection — which is exactly what SSE does without a library.

A reconnecting editor re-syncs one document rather than the whole workspace,
because it sends its Yjs state vector and the server replies with only what it
is missing.

## One agent run, end to end

```
RITZZ panel ──POST /messages──▶ runner.start()
      │                              │ flush every open document to disk
      │                              │ spawn a thread, runtime.bind(root, emitter,
      │                              │   approver, actor)
      │                              ▼
      │                        agents.stream_turn()   ← the real LangGraph
      │                              │
      │   emit() ──────────────┐     │ node updates
      │                        ▼     ▼
      └──SSE◀── _publish() ── agent_messages rows ── hub notices
                   ▲                 │
                   │                 │ a write needs a decision
        approval_requests row ◀──────┘
                   │
      POST /approvals/{id} ──▶ threading.Event ──▶ the tool runs
                                                        │
                        new bytes ──▶ apply_server_text ──▶ open editors
```

The run executes on a worker thread because the harness is synchronous; events
reach the event loop through `call_soon_threadsafe`, and an approval parks that
thread on a `threading.Event` until a collaborator decides over HTTP. A write
that lands during the review is refused rather than applied, because the
approval captured a hash of what was reviewed.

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
