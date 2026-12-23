"""Optional PostgreSQL + ChromaDB project history for RITZZ.

Configure (the older FORGE_* spellings are still accepted):
    RITZZ_DATABASE_URL=postgresql://...
    RITZZ_CHROMA_PATH=.ritzz/chroma
    RITZZ_EMBED_MODEL=nomic-embed-text
    RITZZ_CODEBASE_PATH=.ritzz/codebase

Codebase retrieval also needs an Ollama embedding model, for example:
    ollama pull nomic-embed-text

History stays optional: RITZZ still runs if either service is unavailable. Task
plans and file patches use PostgreSQL when configured and a workspace-local
`ritzz_state.json` fallback otherwise. Table names keep their original `forge_`
prefix so databases written before the rename keep working untouched.
"""
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from runtime import data_dir, project_root, setting

class ProjectHistory:
    """Stores RITZZ events in PostgreSQL and searchable ChromaDB history."""
    def __init__(self, root=None):
        """Set up one workspace's optional database and ChromaDB connections."""
        self.root = Path(root).resolve() if root else project_root()
        self.data_dir = data_dir(self.root)
        self.database_url = setting("DATABASE_URL")
        self.chroma_path = Path(setting("CHROMA_PATH", "") or (self.data_dir / "chroma"))
        if not self.chroma_path.is_absolute():
            self.chroma_path = self.root / self.chroma_path
        self.state_path = self._state_file()
        self.embed_model = setting("EMBED_MODEL", "nomic-embed-text")
        self.pg = None
        self.collection = None
        self._connect_postgres()
        self._connect_chroma()

    def _state_file(self) -> Path:
        """Reuse an existing forge_state.json so older workspaces keep history."""
        legacy = self.data_dir / "forge_state.json"
        return legacy if legacy.is_file() else self.data_dir / "ritzz_state.json"

    def _connect_postgres(self):
        """Connect to PostgreSQL and prepare the event table when available."""
        if not self.database_url:
            return
        try:
            import psycopg
            self.pg = psycopg.connect(self.database_url)
            with self.pg.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS forge_events (
                        id BIGSERIAL PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        payload JSONB NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS forge_events_session_idx
                    ON forge_events(session_id, created_at)
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS forge_task_runs (
                        run_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        user_input TEXT NOT NULL,
                        state JSONB NOT NULL,
                        status TEXT NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS forge_tasks (
                        task_id TEXT PRIMARY KEY,
                        run_id TEXT NOT NULL REFERENCES forge_task_runs(run_id) ON DELETE CASCADE,
                        ordinal INTEGER NOT NULL,
                        name TEXT NOT NULL,
                        description TEXT NOT NULL,
                        dependencies JSONB NOT NULL,
                        affected_files JSONB NOT NULL,
                        status TEXT NOT NULL,
                        attempts INTEGER NOT NULL DEFAULT 0,
                        error TEXT NOT NULL DEFAULT '',
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS forge_file_patches (
                        change_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        file_path TEXT NOT NULL,
                        before_exists BOOLEAN NOT NULL,
                        before_text TEXT,
                        after_exists BOOLEAN NOT NULL,
                        after_text TEXT,
                        before_sha256 TEXT NOT NULL,
                        after_sha256 TEXT NOT NULL,
                        diff TEXT NOT NULL,
                        status TEXT NOT NULL,
                        rollback_of TEXT,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """)
            self.pg.commit()
        except Exception as exc:
            print(f"[HISTORY] PostgreSQL unavailable: {exc}")
            self.pg = None

    def _connect_chroma(self):
        """Open the local ChromaDB collection for project history."""
        try:
            import chromadb
            self.chroma_path.mkdir(parents=True, exist_ok=True)
            client = chromadb.PersistentClient(path=str(self.chroma_path))
            self.collection = client.get_or_create_collection("forge_project_history")
        except Exception as exc:
            print(f"[HISTORY] ChromaDB unavailable: {exc}")
            self.collection = None

    def record(self, session_id: str, event_type: str, payload: dict):
        """Save an event to PostgreSQL and add it to the search index."""
        serializable = json.loads(json.dumps(payload, default=str))
        if self.pg:
            try:
                with self.pg.cursor() as cur:
                    cur.execute(
                        "INSERT INTO forge_events (session_id, event_type, payload) VALUES (%s, %s, %s)",
                        (session_id, event_type, json.dumps(serializable))
                    )
                self.pg.commit()
            except Exception as exc:
                self.pg.rollback()
                print(f"[HISTORY] PostgreSQL write failed: {exc}")
        if self.collection:
            text = f"Event: {event_type}\n{json.dumps(serializable, ensure_ascii=False)}"
            try:
                embedding = self._embed(text)
                self.collection.upsert(
                    ids=[str(uuid.uuid4())],
                    documents=[text],
                    embeddings=[embedding],
                    metadatas=[{"session_id": session_id, "event_type": event_type}]
                )
            except Exception as exc:
                print(f"[HISTORY] ChromaDB indexing failed: {exc}")

    def _embed(self, text: str):
        """Turn text into a vector with the configured Ollama embedding model."""
        from ollama import embeddings
        response = embeddings(model=self.embed_model, prompt=text)
        return response["embedding"]

    def search(self, query: str, limit: int = 5) -> list:
        """Find similar history entries for a text query."""
        if not self.collection:
            return []
        try:
            result = self.collection.query(
                query_embeddings=[self._embed(query)],
                n_results=max(1, limit)
            )
            return (result.get("documents") or [[]])[0]
        except Exception as exc:
            print(f"[HISTORY] Search failed: {exc}")
            return []

    def recent(self, session_id: str, limit: int = 10) -> list:
        """Load the latest saved events for one chat session."""
        if not self.pg:
            return []
        try:
            with self.pg.cursor() as cur:
                cur.execute(
                    "SELECT event_type, payload, created_at FROM forge_events WHERE session_id=%s ORDER BY created_at DESC LIMIT %s",
                    (session_id, limit)
                )
                return [
                    {"event_type": row[0], "payload": row[1], "created_at": row[2].isoformat()}
                    for row in cur.fetchall()
                ]
        except Exception as exc:
            print(f"[HISTORY] Read failed: {exc}")
            return []

    def save_task_run(self, run_id: str, session_id: str, state: dict, tasks: list, status: str):
        """Persist a resumable LangGraph snapshot and its task-level progress."""
        snapshot = json.loads(json.dumps(state, default=str))
        task_rows = json.loads(json.dumps(tasks, default=str))
        user_input = str(snapshot.get("user_input", ""))
        if self.pg:
            import psycopg
            try:
                with self.pg.cursor() as cur:
                    cur.execute("""
                        INSERT INTO forge_task_runs
                            (run_id, session_id, user_input, state, status)
                        VALUES (%s, %s, %s, %s::jsonb, %s)
                        ON CONFLICT (run_id) DO UPDATE SET
                            session_id=EXCLUDED.session_id,
                            user_input=EXCLUDED.user_input,
                            state=EXCLUDED.state,
                            status=EXCLUDED.status,
                            updated_at=NOW()
                    """, (run_id, session_id, user_input, json.dumps(snapshot), status))
                    cur.execute("DELETE FROM forge_tasks WHERE run_id=%s", (run_id,))
                    for ordinal, task in enumerate(task_rows):
                        cur.execute("""
                            INSERT INTO forge_tasks
                                (task_id, run_id, ordinal, name, description, dependencies,
                                 affected_files, status, attempts, error)
                            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s)
                        """, (
                            task["id"], run_id, ordinal, task.get("name", ""),
                            task.get("description", ""),
                            json.dumps(task.get("dependencies", [])),
                            json.dumps(task.get("affected_files", [])),
                            task.get("status", "pending"), task.get("attempts", 0),
                            task.get("error", ""),
                        ))
                self.pg.commit()
                return "postgres"
            except psycopg.Error as exc:
                self.pg.rollback()
                print(f"[HISTORY] PostgreSQL task save failed: {exc}")
        local = self._read_local_state()
        local.setdefault("task_runs", {})[run_id] = {
            "run_id": run_id,
            "session_id": session_id,
            "state": snapshot,
            "tasks": task_rows,
            "status": status,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self._write_local_state(local)
        return "local"

    def load_task_run(self, task_id: str):
        """Find a saved run by one of its task IDs so interrupted work can resume."""
        if self.pg:
            import psycopg
            try:
                with self.pg.cursor() as cur:
                    cur.execute("""
                        SELECT r.run_id, r.session_id, r.state, r.status
                        FROM forge_task_runs r
                        JOIN forge_tasks t ON t.run_id = r.run_id
                        WHERE t.task_id=%s
                    """, (task_id,))
                    row = cur.fetchone()
                    if row:
                        state = row[2] if isinstance(row[2], dict) else json.loads(row[2])
                        cur.execute("""
                            SELECT task_id, name, description, dependencies, affected_files,
                                   status, attempts, error
                            FROM forge_tasks WHERE run_id=%s ORDER BY ordinal
                        """, (row[0],))
                        state["tasks"] = [
                            {
                                "id": item[0], "name": item[1], "description": item[2],
                                "dependencies": self._json_value(item[3]),
                                "affected_files": self._json_value(item[4]),
                                "status": item[5], "attempts": item[6], "error": item[7],
                            }
                            for item in cur.fetchall()
                        ]
                        return {
                            "run_id": row[0], "session_id": row[1],
                            "state": state, "status": row[3],
                        }
            except psycopg.Error as exc:
                self.pg.rollback()
                print(f"[HISTORY] PostgreSQL task read failed: {exc}")
        for run in self._read_local_state().get("task_runs", {}).values():
            if any(task.get("id") == task_id for task in run.get("tasks", [])):
                state = dict(run.get("state", {}))
                state["tasks"] = run.get("tasks", [])
                return {
                    "run_id": run["run_id"], "session_id": run["session_id"],
                    "state": state, "status": run.get("status", "in_progress"),
                }
        return None

    def list_tasks(self, limit: int = 50):
        """List persisted tasks with their current status and resumable IDs."""
        limit = max(1, min(int(limit), 200))
        if self.pg:
            import psycopg
            try:
                with self.pg.cursor() as cur:
                    cur.execute("""
                        SELECT t.task_id, t.run_id, t.name, t.description, t.dependencies,
                               t.affected_files, t.status, t.attempts, t.error,
                               r.updated_at
                        FROM forge_tasks t
                        JOIN forge_task_runs r ON r.run_id=t.run_id
                        ORDER BY r.updated_at DESC, t.ordinal
                        LIMIT %s
                    """, (limit,))
                    return [
                        {
                            "id": row[0], "run_id": row[1], "name": row[2],
                            "description": row[3], "dependencies": self._json_value(row[4]),
                            "affected_files": self._json_value(row[5]), "status": row[6],
                            "attempts": row[7], "error": row[8],
                            "updated_at": row[9].isoformat(),
                        }
                        for row in cur.fetchall()
                    ]
            except psycopg.Error as exc:
                self.pg.rollback()
                print(f"[HISTORY] PostgreSQL task listing failed: {exc}")
        rows = []
        for run in self._read_local_state().get("task_runs", {}).values():
            for task in run.get("tasks", []):
                rows.append({
                    **task, "run_id": run["run_id"],
                    "updated_at": run.get("updated_at", ""),
                })
        return sorted(rows, key=lambda item: item["updated_at"], reverse=True)[:limit]

    def save_patch(self, patch: dict):
        """Store an applied or rejected file diff for history and safe rollback."""
        entry = json.loads(json.dumps(patch, default=str))
        if self.pg:
            import psycopg
            try:
                with self.pg.cursor() as cur:
                    cur.execute("""
                        INSERT INTO forge_file_patches
                            (change_id, session_id, file_path, before_exists, before_text,
                             after_exists, after_text, before_sha256, after_sha256, diff,
                             status, rollback_of)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (change_id) DO NOTHING
                    """, (
                        entry["change_id"], entry.get("session_id", "default"),
                        entry["path"], entry["before_exists"], entry.get("before_text"),
                        entry.get("after_exists", True), entry.get("after_text"),
                        entry["before_sha256"],
                        entry["after_sha256"], entry["diff"], entry["status"],
                        entry.get("rollback_of"),
                    ))
                self.pg.commit()
                return "postgres"
            except psycopg.Error as exc:
                self.pg.rollback()
                print(f"[HISTORY] PostgreSQL patch save failed: {exc}")
        local = self._read_local_state()
        patches = local.setdefault("patches", [])
        if not any(item.get("change_id") == entry["change_id"] for item in patches):
            patches.append(entry)
            self._write_local_state(local)
        return "local"

    def get_patch(self, change_id: str):
        """Load a saved patch record by ID for rollback or inspection."""
        if self.pg:
            import psycopg
            try:
                with self.pg.cursor() as cur:
                    cur.execute("""
                        SELECT change_id, session_id, file_path, before_exists, before_text,
                               after_exists, after_text, before_sha256, after_sha256, diff,
                               status, rollback_of
                        FROM forge_file_patches WHERE change_id=%s
                    """, (change_id,))
                    row = cur.fetchone()
                    if row:
                        return {
                            "change_id": row[0], "session_id": row[1], "path": row[2],
                            "before_exists": row[3], "before_text": row[4],
                            "after_exists": row[5], "after_text": row[6],
                            "before_sha256": row[7], "after_sha256": row[8],
                            "diff": row[9], "status": row[10], "rollback_of": row[11],
                        }
            except psycopg.Error as exc:
                self.pg.rollback()
                print(f"[HISTORY] PostgreSQL patch read failed: {exc}")
        return next((
            item for item in self._read_local_state().get("patches", [])
            if item.get("change_id") == change_id
        ), None)

    def list_patches(self, limit: int = 20):
        """Return recent accepted and rejected file patches for review."""
        limit = max(1, min(int(limit), 100))
        if self.pg:
            import psycopg
            try:
                with self.pg.cursor() as cur:
                    cur.execute("""
                        SELECT change_id, session_id, file_path, status, rollback_of,
                               created_at
                        FROM forge_file_patches
                        ORDER BY created_at DESC LIMIT %s
                    """, (limit,))
                    return [
                        {
                            "change_id": row[0], "session_id": row[1],
                            "path": row[2], "status": row[3],
                            "rollback_of": row[4],
                            "created_at": row[5].isoformat(),
                        }
                        for row in cur.fetchall()
                    ]
            except psycopg.Error as exc:
                self.pg.rollback()
                print(f"[HISTORY] PostgreSQL patch listing failed: {exc}")
        return [
            {
                key: item.get(key) for key in
                ("change_id", "session_id", "path", "status", "rollback_of", "created_at")
            }
            for item in reversed(self._read_local_state().get("patches", [])[-limit:])
        ]

    def _read_local_state(self):
        """Load the small local fallback used when PostgreSQL is not configured."""
        if not self.state_path.exists():
            return {"task_runs": {}, "patches": []}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Could not read local RITZZ state: {exc}") from exc

    def _write_local_state(self, state: dict):
        """Atomically save fallback task and patch history in the workspace."""
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=self.state_path.parent, delete=False
            ) as handle:
                json.dump(state, handle, ensure_ascii=False, indent=2)
                temp_path = Path(handle.name)
            os.replace(temp_path, self.state_path)
        except OSError as exc:
            if temp_path and temp_path.exists():
                temp_path.unlink()
            raise RuntimeError(f"Could not save local RITZZ state: {exc}") from exc

    @staticmethod
    def _json_value(value):
        """Decode JSONB fields regardless of the driver return format."""
        return value if isinstance(value, (dict, list)) else json.loads(value)

    def close(self):
        """Close the PostgreSQL connection."""
        if self.pg:
            self.pg.close()
            self.pg = None
