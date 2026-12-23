# Database schema

One database serves the whole product. It runs on SQLite with no setup, or on
PostgreSQL by setting `RITZZ_DATABASE_URL` — including a Supabase connection
string, since Supabase is PostgreSQL.

Identifiers are 32-character hex strings rather than a native UUID type, so the
same models run on both engines without a dialect branch. Tables are created by
`server/db.py:init_database()` on startup; existing rows are never touched.

## Collaboration tables

Defined in [`server/models.py`](../server/models.py).

### People and access

| Table | Purpose | Notable columns |
|---|---|---|
| `users` | Accounts | `email` (unique), `password_hash` (Argon2id), `avatar_color` for presence |
| `workspaces` | A shared project | `owner_id`, `default_branch`, `archived` |
| `workspace_members` | One person's role in one workspace | `role`, unique on `(workspace_id, user_id)` |
| `invitations` | Invites for an address with no account yet | `token`, `accepted_at`; claimed on signup or next login |

Roles are `owner` > `admin` > `editor` > `viewer`, ranked in `ROLE_RANK` and
used identically by the API and the agent.

### Files and live editing

| Table | Purpose | Notable columns |
|---|---|---|
| `workspace_files` | Metadata for one path; bytes live on disk | `content_sha256`, `updated_by`, unique on `(workspace_id, path)` |
| `document_updates` | CRDT update log, so live edits survive a restart | `payload` (binary), `is_snapshot` |

`document_updates` is append-only and compacted into a single snapshot row once
it passes 200 updates for a path. The file tree itself is read from disk rather
than from `workspace_files`, so it cannot drift out of step with reality.

### Version control

| Table | Purpose | Notable columns |
|---|---|---|
| `blobs` | Deduplicated content, addressed by hash | `sha256` (primary key), `content`, `size` |
| `branches` | A named line of development | `head_commit_id`, unique on `(workspace_id, name)` |
| `commits` | A snapshot attributed to a contributor | `parent_id`, `merge_parent_id`, `author_id`, `agent_session_id` |
| `commit_files` | One path's content in a commit | `blob_sha` (null means deleted), `change` |

`commits.agent_session_id` is set when the change originated with RITZZ, which
is what lets history distinguish a human commit from an approved agent change.

### Agent sessions

| Table | Purpose | Notable columns |
|---|---|---|
| `agent_sessions` | One RITZZ conversation | `visibility` (`shared`/`private`), `status` |
| `agent_messages` | Turns and run events | `role`, `kind`, `data` (JSON) |
| `agent_tasks` | Planned tasks mirrored for collaborators | `status`, `attempts`, `affected_files`, `dependencies` |
| `approval_requests` | A change awaiting a decision | `requested_by`, `decided_by`, `decided_at`, `applied_at`, `diff` |

`approval_requests` is the audit trail the brief asks for: who asked RITZZ for
the work, who approved it, and when it was applied are three separate columns.

### Discussion and history

| Table | Purpose | Notable columns |
|---|---|---|
| `chat_messages` | Workspace discussion | `author_id`, `body` |
| `code_comments` | Comments anchored to lines | `start_line`, `end_line`, `thread_root_id`, `approval_id`, `resolved` |
| `activity` | Append-only record of who did what | `kind`, `summary`, `data` |

`code_comments.approval_id` lets a reviewer discuss a specific diff RITZZ
proposed, rather than only a line of committed code.

## Agent tables (unchanged by the rename)

The harness keeps its own tables, created by
[`Harness/history.py`](../Harness/history.py) with raw SQL when
`RITZZ_DATABASE_URL` points at PostgreSQL:

`forge_events` · `forge_task_runs` · `forge_tasks` · `forge_file_patches`

**These keep their `forge_` prefix on purpose.** Renaming them would orphan
every task run and patch record written before the product was renamed. The
same applies to the Chroma collections `forge_code_chunks` and
`forge_project_history`, the `.forge/` directory and `forge_state.json`, all of
which are still read when present. New workspaces use `.ritzz/` and
`ritzz_state.json`.

Without PostgreSQL these fall back to a JSON file inside the workspace, so the
agent works with no database configured at all.

## Superseded

`supabase/schema.sql` described the original two-table design (`projects`,
`files`) for the single-user IDE. It is kept only until the frontend finishes
migrating off that path, and is not used by RITZZ Core.
