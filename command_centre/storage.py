import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

_SCHEMA_VERSION = 3


class CommandCentreStore:
    """Thread-safe SQLite persistence for projects, tasks, logs, approvals, conflicts, and reviews."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                path TEXT NOT NULL,
                test_command TEXT DEFAULT '',
                default_mode TEXT NOT NULL DEFAULT 'read_only',
                agents_md_hash TEXT DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                parent_task_id TEXT,
                beads_id TEXT,
                project_id TEXT NOT NULL,
                title TEXT NOT NULL,
                prompt TEXT NOT NULL,
                agent TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'read_only',
                role TEXT DEFAULT 'worker',
                status TEXT NOT NULL,
                worktree_path TEXT DEFAULT '',
                branch_name TEXT DEFAULT '',
                exit_code INTEGER,
                result_summary TEXT DEFAULT '',
                recommendation TEXT DEFAULT '',
                error TEXT DEFAULT '',
                log_file TEXT DEFAULT '',
                created_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL
            );

            CREATE TABLE IF NOT EXISTS task_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                ts REAL NOT NULL,
                level TEXT NOT NULL,
                message TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS approvals (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                category TEXT NOT NULL,
                reason TEXT NOT NULL,
                action_summary TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                requested_by TEXT NOT NULL,
                decided_by TEXT DEFAULT '',
                decision_note TEXT DEFAULT '',
                created_at REAL NOT NULL,
                decided_at REAL
            );

            CREATE TABLE IF NOT EXISTS conflicts (
                id TEXT PRIMARY KEY,
                parent_task_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                topic TEXT NOT NULL,
                options_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'unresolved',
                owner_choice TEXT DEFAULT '',
                resolution_notes TEXT DEFAULT '',
                created_at REAL NOT NULL,
                resolved_at REAL
            );

            CREATE TABLE IF NOT EXISTS reviews (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                reviewer_agent TEXT NOT NULL,
                verdict TEXT NOT NULL,
                summary TEXT NOT NULL,
                test_passed INTEGER,
                test_output TEXT DEFAULT '',
                lint_passed INTEGER,
                lint_output TEXT DEFAULT '',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS oauth_clients (
                client_id TEXT PRIMARY KEY,
                client_name TEXT NOT NULL,
                redirect_uris_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS deliverables (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'report',
                title TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                full_path TEXT NOT NULL,
                mime_type TEXT NOT NULL DEFAULT 'text/plain',
                size_bytes INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT DEFAULT '',
                created_at REAL NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
                task_id UNINDEXED,
                title,
                prompt,
                result_summary,
                recommendation,
                deliverables_text
            );

            CREATE TABLE IF NOT EXISTS workflows (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                project_id TEXT NOT NULL,
                prompt TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'read_only',
                agent TEXT DEFAULT '',
                created_at REAL NOT NULL,
                last_run_at REAL
            );
            """
        )
        self._migrate_schema()
        self._conn.commit()

    def _table_columns(self, table: str) -> set[str]:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {r["name"] for r in rows}

    def _migrate_schema(self) -> None:
        proj_cols = self._table_columns("projects")
        if "kind" not in proj_cols:
            self._conn.execute("ALTER TABLE projects ADD COLUMN kind TEXT NOT NULL DEFAULT 'git'")
        if "description" not in proj_cols:
            self._conn.execute("ALTER TABLE projects ADD COLUMN description TEXT DEFAULT ''")

        task_cols = self._table_columns("tasks")
        if "verification_status" not in task_cols:
            self._conn.execute(
                "ALTER TABLE tasks ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'unverified'"
            )
        if "retried_from" not in task_cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN retried_from TEXT DEFAULT ''")
        if "deliverables_dir" not in task_cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN deliverables_dir TEXT DEFAULT ''")

        ver = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if ver < _SCHEMA_VERSION:
            self._conn.execute(
                "UPDATE tasks SET verification_status = 'verified' WHERE status = 'verified' AND verification_status = 'unverified'"
            )
            self._conn.execute(
                "UPDATE tasks SET verification_status = 'needs_verification' WHERE status = 'completed' AND verification_status = 'unverified'"
            )
            self._conn.execute("DELETE FROM tasks_fts")
            task_ids = [r["id"] for r in self._conn.execute("SELECT id FROM tasks").fetchall()]
            for tid in task_ids:
                self._sync_task_fts(tid)
            self._conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def _sync_task_fts(self, task_id: str) -> None:
        row = self._conn.execute(
            "SELECT id, title, prompt, result_summary, recommendation FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
        self._conn.execute("DELETE FROM tasks_fts WHERE task_id = ?", (task_id,))
        if not row:
            return
        dels = self._conn.execute(
            "SELECT title, relative_path, kind FROM deliverables WHERE task_id = ?",
            (task_id,),
        ).fetchall()
        del_text = " ".join(f"{d['title']} {d['relative_path']} {d['kind']}" for d in dels)
        self._conn.execute(
            "INSERT INTO tasks_fts (task_id, title, prompt, result_summary, recommendation, deliverables_text) VALUES (?, ?, ?, ?, ?, ?)",
            (
                row["id"],
                row["title"] or "",
                row["prompt"] or "",
                row["result_summary"] or "",
                row["recommendation"] or "",
                del_text,
            ),
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def recover_orphaned_tasks(self) -> int:
        """Mark tasks left in running/queued state after an ungraceful shutdown as failed."""
        now = time.time()
        msg = "Interrupted by previous Command Centre shutdown or restart."
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM tasks WHERE status IN ('running', 'queued')"
            ).fetchall()
            if not rows:
                return 0
            ids = [r["id"] for r in rows]
            self._conn.execute(
                """
                UPDATE tasks
                SET status = 'failed', error = ?, finished_at = ?
                WHERE status IN ('running', 'queued')
                """,
                (msg, now),
            )
            for tid in ids:
                self._conn.execute(
                    "INSERT INTO task_logs (task_id, ts, level, message) VALUES (?, ?, 'WARN', ?)",
                    (tid, now, msg),
                )
            self._conn.commit()
            return len(ids)

    # --- Projects ---
    def upsert_project(
        self,
        project_id: str,
        name: str,
        path: str,
        test_command: str = "",
        default_mode: str = "read_only",
        agents_md_hash: str = "",
        kind: str = "git",
        description: str = "",
    ) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO projects (
                    id, name, path, test_command, default_mode, agents_md_hash, kind, description, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    path=excluded.path,
                    test_command=excluded.test_command,
                    default_mode=excluded.default_mode,
                    agents_md_hash=excluded.agents_md_hash,
                    kind=excluded.kind,
                    description=excluded.description,
                    updated_at=excluded.updated_at
                """,
                (project_id, name, path, test_command, default_mode, agents_md_hash, kind, description, now, now),
            )
            self._conn.commit()
            return self.get_project(project_id)  # type: ignore[return-value]

    def get_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            return dict(row) if row else None

    def list_projects(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM projects ORDER BY id").fetchall()
            return [dict(r) for r in rows]

    # --- Tasks ---
    def create_task(self, task_data: Dict[str, Any]) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tasks (
                    id, parent_task_id, beads_id, project_id, title, prompt, agent, mode,
                    role, status, verification_status, retried_from, deliverables_dir,
                    worktree_path, branch_name, log_file, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_data["id"],
                    task_data.get("parent_task_id"),
                    task_data.get("beads_id"),
                    task_data["project_id"],
                    task_data["title"],
                    task_data["prompt"],
                    task_data["agent"],
                    task_data.get("mode", "read_only"),
                    task_data.get("role", "worker"),
                    task_data.get("status", "queued"),
                    task_data.get("verification_status", "unverified"),
                    task_data.get("retried_from", ""),
                    task_data.get("deliverables_dir", ""),
                    task_data.get("worktree_path", ""),
                    task_data.get("branch_name", ""),
                    task_data.get("log_file", ""),
                    now,
                ),
            )
            self._sync_task_fts(task_data["id"])
            self._conn.commit()
            return self.get_task(task_data["id"])  # type: ignore[return-value]

    def update_task(self, task_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        if not fields:
            return self.get_task(task_id)
        allowed = {
            "status",
            "verification_status",
            "retried_from",
            "deliverables_dir",
            "worktree_path",
            "branch_name",
            "exit_code",
            "result_summary",
            "recommendation",
            "error",
            "log_file",
            "started_at",
            "finished_at",
            "beads_id",
        }
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return self.get_task(task_id)
        assignments = ", ".join(f"{k} = ?" for k in clean.keys())
        values = list(clean.values()) + [task_id]
        with self._lock:
            self._conn.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", values)
            self._sync_task_fts(task_id)
            self._conn.commit()
            return self.get_task(task_id)

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return dict(row) if row else None

    def list_tasks(
        self,
        limit: int = 50,
        status: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        project_id: Optional[str] = None,
        query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if query and query.strip():
            return self.search_tasks(
                query.strip(),
                limit=limit,
                status=status,
                project_id=project_id,
                parent_task_id=parent_task_id,
            )
        sql = "SELECT * FROM tasks WHERE 1=1"
        params: List[Any] = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if parent_task_id:
            sql += " AND parent_task_id = ?"
            params.append(parent_task_id)
        if project_id:
            sql += " AND project_id = ?"
            params.append(project_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(500, int(limit))))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def search_tasks(
        self,
        query: str,
        limit: int = 50,
        status: Optional[str] = None,
        project_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clean = (query or "").strip()
        if not clean:
            return self.list_tasks(
                limit=limit,
                status=status,
                parent_task_id=parent_task_id,
                project_id=project_id,
            )
        tokens = re.findall(r"[a-zA-Z0-9_]+", clean)
        lim = max(1, min(500, int(limit)))
        with self._lock:
            if tokens:
                fts_expr = " AND ".join(f'"{tok}"*' for tok in tokens[:8])
                sql = (
                    "SELECT t.* FROM tasks_fts f "
                    "JOIN tasks t ON t.id = f.task_id "
                    "WHERE tasks_fts MATCH ?"
                )
                params: List[Any] = [fts_expr]
                if status:
                    sql += " AND t.status = ?"
                    params.append(status)
                if project_id:
                    sql += " AND t.project_id = ?"
                    params.append(project_id)
                if parent_task_id:
                    sql += " AND t.parent_task_id = ?"
                    params.append(parent_task_id)
                sql += " ORDER BY bm25(tasks_fts), t.created_at DESC LIMIT ?"
                params.append(lim)
                try:
                    rows = self._conn.execute(sql, params).fetchall()
                    return [dict(r) for r in rows]
                except sqlite3.Error:
                    pass

            escaped = clean.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{escaped}%"
            sql = (
                "SELECT DISTINCT t.* FROM tasks t "
                "LEFT JOIN deliverables d ON d.task_id = t.id "
                "WHERE (t.title LIKE ? ESCAPE '\\' OR t.prompt LIKE ? ESCAPE '\\' "
                "OR t.result_summary LIKE ? ESCAPE '\\' OR t.recommendation LIKE ? ESCAPE '\\' "
                "OR d.title LIKE ? ESCAPE '\\' OR d.relative_path LIKE ? ESCAPE '\\')"
            )
            params = [like, like, like, like, like, like]
            if status:
                sql += " AND t.status = ?"
                params.append(status)
            if project_id:
                sql += " AND t.project_id = ?"
                params.append(project_id)
            if parent_task_id:
                sql += " AND t.parent_task_id = ?"
                params.append(parent_task_id)
            sql += " ORDER BY t.created_at DESC LIMIT ?"
            params.append(lim)
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    # --- Deliverables ---
    def add_deliverable(
        self,
        deliverable_id: str,
        task_id: str,
        kind: str,
        title: str,
        relative_path: str,
        full_path: str,
        mime_type: str = "text/plain",
        size_bytes: int = 0,
        sha256: str = "",
    ) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM deliverables WHERE task_id = ? AND relative_path = ?",
                (task_id, relative_path),
            ).fetchone()
            target_id = existing["id"] if existing else deliverable_id
            self._conn.execute(
                """
                INSERT OR REPLACE INTO deliverables (
                    id, task_id, kind, title, relative_path, full_path, mime_type, size_bytes, sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    target_id,
                    task_id,
                    kind,
                    title,
                    relative_path,
                    full_path,
                    mime_type,
                    int(size_bytes),
                    sha256,
                    now,
                ),
            )
            self._sync_task_fts(task_id)
            self._conn.commit()
            return self.get_deliverable(target_id)  # type: ignore[return-value]

    def get_deliverable(self, deliverable_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM deliverables WHERE id = ?", (deliverable_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_deliverables(self, task_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM deliverables WHERE task_id = ? ORDER BY created_at ASC, relative_path ASC",
                (task_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Logs ---
    def add_log(self, task_id: str, message: str, level: str = "INFO") -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO task_logs (task_id, ts, level, message) VALUES (?, ?, ?, ?)",
                (task_id, now, level, message[:4000]),
            )
            self._conn.commit()

    def get_logs(self, task_id: str, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, level, message FROM task_logs WHERE task_id = ? ORDER BY id ASC LIMIT ?",
                (task_id, max(1, min(1000, int(limit)))),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Approvals ---
    def create_approval(
        self,
        approval_id: str,
        task_id: str,
        category: str,
        reason: str,
        action_summary: str,
        requested_by: str = "orchestrator",
    ) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO approvals (id, task_id, category, reason, action_summary, status, requested_by, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (approval_id, task_id, category, reason, action_summary, requested_by, now),
            )
            self._conn.commit()
            return self.get_approval(approval_id)  # type: ignore[return-value]

    def decide_approval(
        self,
        approval_id: str,
        approved: bool,
        decided_by: str = "owner",
        note: str = "",
    ) -> Optional[Dict[str, Any]]:
        status = "approved" if approved else "denied"
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE approvals
                SET status = ?, decided_by = ?, decision_note = ?, decided_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (status, decided_by, note, now, approval_id),
            )
            self._conn.commit()
            return self.get_approval(approval_id)

    def get_approval(self, approval_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            return dict(row) if row else None

    def list_approvals(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        query = "SELECT * FROM approvals"
        params: List[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    # --- Conflicts ---
    def create_conflict(
        self,
        conflict_id: str,
        parent_task_id: str,
        project_id: str,
        topic: str,
        options: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO conflicts (id, parent_task_id, project_id, topic, options_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'unresolved', ?)
                """,
                (conflict_id, parent_task_id, project_id, topic, json.dumps(options), now),
            )
            self._conn.commit()
            return self.get_conflict(conflict_id)  # type: ignore[return-value]

    def resolve_conflict(
        self,
        conflict_id: str,
        owner_choice: str,
        resolution_notes: str = "",
    ) -> Optional[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE conflicts
                SET status = 'resolved', owner_choice = ?, resolution_notes = ?, resolved_at = ?
                WHERE id = ?
                """,
                (owner_choice, resolution_notes, now, conflict_id),
            )
            self._conn.commit()
            return self.get_conflict(conflict_id)

    def get_conflict(self, conflict_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM conflicts WHERE id = ?", (conflict_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["options"] = json.loads(d.pop("options_json"))
            return d

    def list_conflicts(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        query = "SELECT * FROM conflicts"
        params: List[Any] = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["options"] = json.loads(d.pop("options_json"))
                out.append(d)
            return out

    # --- Reviews ---
    def create_review(
        self,
        review_id: str,
        task_id: str,
        reviewer_agent: str,
        verdict: str,
        summary: str,
        test_passed: Optional[bool] = None,
        test_output: str = "",
        lint_passed: Optional[bool] = None,
        lint_output: str = "",
    ) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO reviews (
                    id, task_id, reviewer_agent, verdict, summary,
                    test_passed, test_output, lint_passed, lint_output, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    review_id,
                    task_id,
                    reviewer_agent,
                    verdict,
                    summary,
                    None if test_passed is None else (1 if test_passed else 0),
                    test_output[:4000],
                    None if lint_passed is None else (1 if lint_passed else 0),
                    lint_output[:4000],
                    now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM reviews WHERE id = ?", (review_id,)).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def list_reviews(self, task_id: Optional[str] = None) -> List[Dict[str, Any]]:
        query = "SELECT * FROM reviews"
        params: List[Any] = []
        if task_id:
            query += " WHERE task_id = ?"
            params.append(task_id)
        query += " ORDER BY created_at DESC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    # --- OAuth Dynamic Clients ---
    def register_oauth_client(
        self, client_id: str, client_name: str, redirect_uris: List[str]
    ) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO oauth_clients (client_id, client_name, redirect_uris_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (client_id, client_name, json.dumps(redirect_uris), now),
            )
            self._conn.commit()

    def get_oauth_client(self, client_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM oauth_clients WHERE client_id = ?", (client_id,)
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["redirect_uris"] = json.loads(d.pop("redirect_uris_json"))
            return d

    # --- Saved Workflows ---
    def create_workflow(
        self,
        workflow_id: str,
        name: str,
        project_id: str,
        prompt: str,
        mode: str = "read_only",
        agent: str = "",
        description: str = "",
    ) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO workflows (id, name, description, project_id, prompt, mode, agent, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (workflow_id, name, description, project_id, prompt, mode, agent, now),
            )
            self._conn.commit()
            return self.get_workflow(workflow_id)  # type: ignore[return-value]

    def get_workflow(self, workflow_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,)).fetchone()
            return dict(row) if row else None

    def list_workflows(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM workflows ORDER BY created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def touch_workflow(self, workflow_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE workflows SET last_run_at = ? WHERE id = ?",
                (time.time(), workflow_id),
            )
            self._conn.commit()

    def delete_workflow(self, workflow_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM workflows WHERE id = ?", (workflow_id,))
            self._conn.commit()
            return cur.rowcount > 0
