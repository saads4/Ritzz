# RITZZ — Your Collaborative AI Coding Environment

A browser IDE where a team edits the same project together, and RITZZ — an
agentic AI assistant that understands the whole codebase — plans, writes,
debugs and verifies code alongside them, under the same permissions they have.

```
Developers ──▶ Next.js IDE ──▶ RITZZ Core (FastAPI) ──▶ RITZZ agent (LangGraph)
                  live editing · presence · diffs      AST graph · RAG · tools
```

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
| Real-time editing and presence | **Done** — CRDT documents, cursors, who-is-where |
| Agent core | **Done** — per-workspace context, pluggable IO, role-aware permissions |
| Agent sessions over the API | In progress — streaming, approvals, shared/private sessions |
| Version control | Schema done, routers in progress |
| Project intelligence endpoints | Schema done, routers in progress |
| Collaborative frontend | In progress — the IDE shell still uses the original single-user path |

**The frontend has not yet been migrated.** The editor at `/project/[id]` still
talks to the original Supabase backend, whose project no longer exists, so
cloud projects are currently offline; local-folder mode still works. The
RITZZ Core backend above is complete and tested, and the frontend moves onto it
next. `supabase/` is kept until that migration lands.

## Testing

```powershell
python -m pytest     # 20 passed — 9 service, 11 agent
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
