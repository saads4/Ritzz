# RITZZ — Your Personal Engineering Intelligence Lab

A browser IDE where a team edits the same project together, and RITZZ — an
agentic AI assistant that understands the whole codebase — plans, writes,
debugs and verifies code alongside them, under the same permissions they have.

```
Developers ──▶ Next.js IDE ──▶ RITZZ Core (FastAPI) ──▶ RITZZ agent (LangGraph)
                  live editing · presence · diffs      AST graph · RAG · tools
```

Open a workspace and you get the editor and the agent side by side. A top bar
carries the workspace switcher, branch, collaborators and RITZZ's current
state; an activity rail on the left switches the side panel between the file
explorer, source control, search, the knowledge graph, diagnostics and
workspace settings; the shared editor sits in the middle over a console and
terminal drawer; and a resizable RITZZ panel on the right streams the agent's
reasoning, tool calls, diffs and test results as they happen.

The interface is a dark engineering-lab theme — graphite surfaces, hairline
borders, a cyan instrument accent, Inter for the UI and JetBrains Mono for
code. RITZZ's emblem doubles as the state indicator, and every state it shows
(idle, thinking, executing, verifying, completed, error) is derived from real
backend events, never simulated. All motion respects
`prefers-reduced-motion`.

## What it does

**Edit together.** Every open file is a CRDT document. Two people typing in the
same file both keep their work — no last-write-wins, no silent overwrites. You
see who is in the workspace, which file they have open, and where their cursor
is.

**Work with an agent that stays inside the lines.** RITZZ plans a change,
generates it, verifies the syntax, runs the tests and repairs what fails. Every
file it touches is shown as a unified diff and needs a human decision. It runs
with the identity and role of whoever asked — a viewer cannot use it to edit a
workspace they may only read.

**Keep the history.** Commits, branches and the agent's own patch history are
attributable: who asked, who approved, who applied.

**Understand the project.** An AST knowledge graph of files, classes, functions
and dependencies, plus ChromaDB retrieval, re-indexed incrementally as the code
changes.

## Quick start

```powershell
npm install
py -m venv .venv; .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
ollama pull qwen3:4b; ollama pull nomic-embed-text

python -m uvicorn server.main:app --reload --port 8000   # backend
npm run dev                                              # frontend
```

Open <http://localhost:3000>. No database setup is needed — SQLite is the
default. Full instructions, configuration and troubleshooting are in
[docs/setup.md](docs/setup.md).

## Documentation

| | |
|---|---|
| [Architecture](docs/architecture.md) | How the pieces fit, and why this shape |
| [Database schema](docs/database.md) | Every table, and what stays `forge_` on purpose |
| [API reference](docs/api.md) | REST endpoints and both WebSocket protocols |
| [Collaboration model](docs/collaboration.md) | CRDTs, presence, roles, concurrency control |
| [RITZZ agent](docs/agent.md) | The LangGraph workflow, tools, permissions, knowledge graph |
| [Setup](docs/setup.md) | Install, configure, run, troubleshoot |
| [Testing](docs/testing.md) | What is covered, and current results |

## Repository layout

```
src/            Next.js frontend — editor shell, panels, pages
server/         RITZZ Core: FastAPI service
  routers/        auth · workspaces · files · sockets
  realtime/       presence hub · CRDT documents
  workspaces/     working trees, path containment, file locks
  tests/
Harness/        The RITZZ agent — LangGraph, tools, AST graph, quality
executor/       Docker sandbox for running user code
docs/           Documentation
data/           Runtime storage (git-ignored)
```

The agent is imported, not vendored: `server/harness_bridge.py` puts
`Harness/` on the import path, so it still runs standalone with
`python agents.py`.

## Status

| Area | State |
|---|---|
| Accounts, sessions, roles | **Done** — Argon2, cookie sessions, 4 roles enforced in API and agent |
| Workspaces and membership | **Done** — invitations, role changes, activity feed |
| File tree and contents | **Done** — path containment, per-file locks, attribution |
| Real-time editing and presence | **Done** — CRDT documents, live cursors, who-is-where |
| Agent core | **Done** — per-workspace context, pluggable IO, role-aware permissions |
| Agent sessions over the API | **Done** — SSE streaming, approvals, shared/private sessions |
| Version control | **Done** — commits, branches, checkout, diffs |
| Project intelligence endpoints | **Done** — knowledge graph and patch history |
| Collaborative frontend | **Done** — the IDE at `/workspace/[id]`, with the RITZZ panel beside it |

The IDE lives at `/workspace/[id]`: file explorer, tabbed Monaco editor bound to
the shared CRDT document, source control, console and terminal, with the RITZZ
panel on the right. Local-folder mode (`/local`) still works without a backend.

Not implemented: merging one branch into another (`MergeRequest` exists in the
schema but has no route), and the integrated terminal runs the active file
rather than an interactive shell. The files under `src/app/project/`,
`src/app/api/projects/`, `src/app/api/files/`, `src/lib/supabase.ts`,
`src/lib/localDb.ts` and `supabase/` belong to the superseded Supabase path and
are no longer reachable from the UI; they are safe to delete.

## Testing

```powershell
python -m pytest     # 75 passed — 17 service, 58 agent
npm run lint
npx tsc --noEmit
```

See [docs/testing.md](docs/testing.md) for what each test asserts, including the
concurrent-edit test and the role matrix.

## Requirements

Node.js 20+, Python 3.10+, Ollama. Docker Desktop is optional (the Run button),
PostgreSQL is optional (SQLite is the default). Windows is the primary target.

## Security notes

- The agent's command runner uses PowerShell with timeouts. It is **not** an OS
  sandbox — untrusted code belongs in the Docker executor.
- Set `RITZZ_SECRET_KEY` for anything beyond local development.
- `.env` and `.env.local` are git-ignored; no credentials are committed.
