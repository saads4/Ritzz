# Setup

Windows is the primary target; the same commands work on macOS and Linux apart
from the virtualenv activation line.

## Requirements

| | Needed for |
|---|---|
| Node.js 20+ and npm | The frontend |
| Python 3.10+ | RITZZ Core and the agent |
| [Ollama](https://ollama.com) | The agent's model |
| Docker Desktop | **Optional** — the code-execution sandbox (the Run button) |
| PostgreSQL | **Optional** — SQLite is the default |

## Install

```powershell
# 1. Frontend
npm install

# 2. Backend and agent
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt

# 3. Models
ollama pull qwen3:4b
ollama pull nomic-embed-text
```

`nomic-embed-text` is a **separate pull from the chat model**. Without it the
agent still works and the knowledge graph still builds, but semantic retrieval
is unavailable — RITZZ reports this rather than failing silently.

## Configure

Both files have working defaults; copy them only if you need to change
something.

```powershell
copy .env.local.example .env.local   # frontend
copy .env.example .env               # backend
```

**Frontend** (`.env.local`)

| Variable | Default | Purpose |
|---|---|---|
| `NEXT_PUBLIC_RITZZ_API_URL` | `http://localhost:8000` | Where RITZZ Core is |
| `EXECUTOR_URL` | `http://localhost:4000` | Server-only; the run sandbox |
| `NEXT_PUBLIC_TERMINAL_WS_URL` | empty | A sandboxed terminal service, if you have one |

**Backend** (`.env`, all optional)

| Variable | Default | Purpose |
|---|---|---|
| `RITZZ_DATABASE_URL` | SQLite in `data/` | PostgreSQL or Supabase connection string |
| `RITZZ_SECRET_KEY` | generated into `data/.session_key` | Session signing key |
| `RITZZ_DATA_DIR` | `./data` | Workspaces and database |
| `RITZZ_ALLOWED_ORIGINS` | `http://localhost:3000` | CORS origins, comma-separated |
| `RITZZ_MODEL` | `qwen3:4b` | Chat model |
| `RITZZ_APPROVAL_TIMEOUT` | `900` | Seconds a run waits for a review |
| `RITZZ_ALLOW_SIGNUP` | `true` | Set `false` to close registration |

Never commit `.env` or `.env.local`; both are git-ignored. Set
`RITZZ_SECRET_KEY` explicitly for anything beyond local development — the
generated key is convenience, not a shared secret.

### Using PostgreSQL

```powershell
$env:RITZZ_DATABASE_URL = "postgresql://user:password@localhost:5432/ritzz"
```

Create the database first (`createdb ritzz`); tables are created on startup.
Because Supabase is PostgreSQL, a Supabase connection string works here too.

## Run

Three terminals, or two without the sandbox:

```powershell
# RITZZ Core
.\.venv\Scripts\Activate.ps1
python -m uvicorn server.main:app --reload --port 8000

# Frontend
npm run dev

# Optional: the execution sandbox
docker compose up --build -d
```

Open <http://localhost:3000>, create an account, and make a workspace — that
opens the IDE at `/workspace/<id>`: files on the left, the shared editor in the
middle, and the RITZZ panel on the right. Invite a second person from the
toolbar and open the same file in another browser to see live editing.

`/local` still edits a folder on this machine through the File System Access
API, with no backend and no collaboration.

Confirm the backend with:

```powershell
curl http://localhost:8000/health
```

It reports which database and model the instance actually picked up — the
quickest way to see whether your configuration took effect. Interactive API
docs are at <http://localhost:8000/docs>.

## The agent on its own

The harness is still a standalone CLI:

```powershell
cd Harness
python agents.py
```

It treats the current directory as the workspace, asks for approval at the
terminal, and prints progress — exactly as before the integration. `tasks`
lists saved progress and `resume <task-id>` continues an interrupted run.

## Verify

```powershell
python -m pytest        # backend + agent, from the repository root
npm run lint
npx tsc --noEmit
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `401` on every API call | The cookie is missing. Requests need `credentials: "include"`, and the browser origin must be in `RITZZ_ALLOWED_ORIGINS`. |
| Sessions drop on restart | `data/.session_key` is not writable. Set `RITZZ_SECRET_KEY` instead. |
| "Codebase retrieval is unavailable" | `ollama pull nomic-embed-text`, and check Ollama is running. The graph still works without it. |
| Run button fails (502) | Docker Desktop is not running. `docker compose logs executor`. |
| `no password supplied` from PostgreSQL | `RITZZ_DATABASE_URL` needs the password, or use the SQLite default. |
| Local-folder mode unavailable | The File System Access API needs Chrome or Edge. |
| Frontend type errors after a pull | Delete `.next`, `npm install`, then `npx tsc --noEmit`. |
| The RITZZ panel sits on "Working…" for minutes | Expected on CPU-only Ollama: one model call takes several minutes. `ollama ps` shows `100% CPU` when there is no GPU. Each step still streams as it completes. |
| RITZZ answers but never proposes a change | Check the panel for a `tool` event saying `not approved`, and that your role is `editor` or above — a viewer's writes are denied by policy. |
| An approval card never appears | The run must be live for a decision to reach it. After a backend restart, old pending requests can be decided but report that nothing was applied. |

## Execution sandbox

`docker-compose.yml` builds one image containing Python, GCC, G++, Node.js and
esbuild. `POST http://localhost:4000/execute` takes `{language, source, stdin}`.
Each run gets a fresh container with no network, 0.5 CPU, 128 MB memory, a
5-second timeout, a process limit, a read-only filesystem, dropped
capabilities, and automatic cleanup.

Runnable: Python, C, C++, JavaScript, JSX, TSX. HTML and CSS are preview files
rendered in a sandboxed iframe instead.

> If you configure `NEXT_PUBLIC_TERMINAL_WS_URL`, point it at a sandboxed
> service that enforces authentication, command allowlists and resource limits.
> Never point it at an unrestricted host shell. Left empty, the terminal panel
> runs a small built-in command set and nothing else.
