import base64
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from command_centre.adapters import (
    AntigravityAdapter,
    BaseAgentAdapter,
    ClaudeAdapter,
    CodexAdapter,
    ToolkitIntegrations,
)
from command_centre.capabilities import (
    LocalDataAnalysisAdapter,
    LocalFileProcessorAdapter,
    LocalOllamaAdapter,
)
from command_centre.config import CommandCentreConfig
from command_centre.orchestrator import CommandCentreOrchestrator
from command_centre.security import (
    TokenManager,
    evaluate_action_risk,
    is_valid_oauth_redirect_uri,
    resolve_deliverable_path,
    resolve_safe_subpath,
)
from command_centre.server import CommandCentreWebApp, start_server
from command_centre.storage import CommandCentreStore


class _FakeAdapter(BaseAgentAdapter):
    def __init__(
        self,
        name: str,
        stdout_text: str = "",
        returncode: int = 0,
        write_file: str = "",
        auth_ok: bool = True,
        delay_sec: float = 0.0,
    ):
        super().__init__(executable=name, timeout_sec=10)
        self.name = name
        self._stdout_text = stdout_text
        self._returncode = returncode
        self._write_file = write_file
        self._auth_ok = auth_ok
        self._delay_sec = delay_sec
        self.seen_prompts = []
        self.seen_modes = []

    def check_auth(self):
        return (self._auth_ok, "Authenticated" if self._auth_ok else "Not logged in")

    def probe(self):
        return {
            "agent": self.name,
            "executable": self.name,
            "available": "true" if self._auth_ok else "false",
            "installed": "true",
            "authenticated": "true" if self._auth_ok else "false",
            "auth_status": "Authenticated" if self._auth_ok else "Not logged in",
            "version": "1.0-mock",
        }

    def build_command(self, prompt: str, workdir: Path, mode: str):
        return [self.name], prompt

    def execute(self, prompt: str, workdir: Path, mode: str = "read_only", task_id: str = ""):
        if self._delay_sec > 0:
            time.sleep(self._delay_sec)
        self.seen_prompts.append(prompt)
        self.seen_modes.append(mode)
        if self._write_file and mode == "worktree_write":
            target = Path(workdir) / self._write_file
            target.write_text("# modified by mock agent\n", encoding="utf-8")
        proc = subprocess.CompletedProcess(
            args=[self.name],
            returncode=self._returncode,
            stdout=self._stdout_text,
            stderr="" if self._returncode == 0 else "mock failure",
        )
        self._run = lambda *a, **kw: proc
        return super().execute(prompt, workdir, mode=mode, task_id=task_id)


def _init_temp_git_repo(root: Path) -> Path:
    repo = root / "sample_repo"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@local"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True)
    (repo / "AGENTS.md").write_text("RULE: Never modify production secrets.\n", encoding="utf-8")
    (repo / "app.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "test_app.py").write_text(
        "import unittest\n\nfrom app import add\n\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    return repo


class CommandCentreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.repo_path = _init_temp_git_repo(self.tmp_path)
        self.cfg = CommandCentreConfig(
            data_dir=self.tmp_path / "data",
            logs_dir=self.tmp_path / "logs",
            worktrees_dir=self.tmp_path / "worktrees",
            deliverables_dir=self.tmp_path / "deliverables",
            db_path=self.tmp_path / "data" / "cc.db",
            token_path=self.tmp_path / "data" / "token.txt",
            default_projects={},
            max_concurrent_agents=2,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_risk_gate_redirect_validation_and_path_traversal(self):
        self.assertTrue(evaluate_action_risk("Run pip install requests").requires_approval)
        self.assertTrue(evaluate_action_risk("git push origin main").requires_approval)
        self.assertTrue(evaluate_action_risk("Set SIMULATION_MODE = False").requires_approval)
        self.assertTrue(evaluate_action_risk("edit AGENTS.md").requires_approval)
        self.assertTrue(evaluate_action_risk("dump .env secrets").requires_approval)
        self.assertTrue(evaluate_action_risk("inspect", mode="worktree_write", allow_worktree_writes=False).requires_approval)
        self.assertFalse(evaluate_action_risk("Inspect main.py read-only", mode="read_only").requires_approval)

        self.assertTrue(is_valid_oauth_redirect_uri("https://chatgpt.com/connector_platform_oauth_redirect"))
        self.assertTrue(is_valid_oauth_redirect_uri("http://127.0.0.1:9999/callback"))
        self.assertFalse(is_valid_oauth_redirect_uri("http://evil.example.com/cb"))
        self.assertFalse(is_valid_oauth_redirect_uri("javascript:alert(1)"))

        with self.assertRaises(ValueError):
            resolve_safe_subpath(self.tmp_path, "../escape.txt")

    def test_adapter_commands_auth_probes_and_timeout(self):
        codex_ro = CodexAdapter("codex.exe").build_command("hello", self.repo_path, "read_only")
        self.assertIn("read-only", codex_ro[0])
        self.assertIn('approval_policy="never"', codex_ro[0])
        self.assertNotIn("--skip-git-repo-check", codex_ro[0])

        codex_nongit = CodexAdapter("codex.exe").build_command("hello", self.tmp_path, "deliverable_dir")
        self.assertIn("--skip-git-repo-check", codex_nongit[0])

        claude_ro = ClaudeAdapter("claude.exe").build_command("hello", self.repo_path, "read_only")
        self.assertIn("plan", claude_ro[0])
        self.assertIn("Read,Glob,Grep", claude_ro[0])

        agy_ro = AntigravityAdapter("agy.exe").build_command("line1\nline2", self.repo_path, "read_only")
        self.assertIn("plan", agy_ro[0])
        self.assertIn("--settings", agy_ro[0])
        self.assertIn("--print=line1 line2", agy_ro[0])

        # Bounded argv protection on Antigravity
        huge = AntigravityAdapter("agy.exe").build_command("x" * 9000, self.repo_path, "read_only")
        self.assertTrue(huge[0][-1].startswith("--print="))
        self.assertLess(len(huge[0][-1]), 6600)

        # Auth status check on mocked Claude JSON output
        claude_unauth = ClaudeAdapter(
            "claude.exe",
            runner=lambda *a, **k: subprocess.CompletedProcess(["claude"], 1, '{"loggedIn": false, "authMethod": "none"}', ""),
        )
        p = claude_unauth.probe()
        self.assertEqual(p["authenticated"], "false")
        # --version mock uses same runner so test direct check_auth & execute
        self.assertEqual(claude_unauth.check_auth()[0], False)

        # Timeout handling
        def _raise_timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="codex", timeout=1)

        timed_out = CodexAdapter("codex.exe", timeout_sec=1, runner=_raise_timeout)
        res_to = timed_out.execute("hi", self.repo_path, "read_only")
        self.assertFalse(res_to.ok)
        self.assertIn("Timed out", res_to.summary)

        # Headless auto-denied zero-exit detection
        denied_res = AntigravityAdapter("agy.exe")._build_result(
            0,
            "",
            'jetski: no output produced — a tool required the "command" permission that headless mode cannot prompt for, so it was auto-denied.',
            "agy --mode plan",
        )
        self.assertFalse(denied_res.ok)

    def test_orphaned_task_recovery_on_restart(self):
        store = CommandCentreStore(self.cfg.db_path)
        store.create_task(
            {
                "id": "task-orphan-1",
                "project_id": "sample",
                "title": "Orphaned",
                "prompt": "p",
                "agent": "codex",
                "status": "running",
            }
        )
        store.close()

        orch = CommandCentreOrchestrator(
            config=self.cfg,
            adapters={"codex": _FakeAdapter("codex"), "claude": _FakeAdapter("claude"), "antigravity": _FakeAdapter("antigravity")},
        )
        try:
            recovered = orch.store.get_task("task-orphan-1")
            self.assertEqual(recovered["status"], "failed")
            self.assertIn("restart", recovered["error"].lower())
        finally:
            orch.shutdown()

    def test_approval_enforcement_and_owner_gate(self):
        codex = _FakeAdapter("codex", stdout_text="Installed.\nRECOMMENDATION: done")
        orch = CommandCentreOrchestrator(
            config=self.cfg,
            adapters={"codex": codex, "claude": _FakeAdapter("claude"), "antigravity": _FakeAdapter("antigravity")},
        )
        try:
            orch.register_project("sample", "Sample", str(self.repo_path), default_mode="worktree_write")
            blocked = orch.submit_task(
                project_id="sample",
                title="Install dep",
                prompt="Run pip install httpx inside repo",
                agent="codex",
                mode="worktree_write",
                run_async=False,
            )
            self.assertEqual(blocked["status"], "awaiting_approval")
            self.assertEqual(len(codex.seen_prompts), 0)

            apr_id = blocked["approval"]["id"]
            with self.assertRaises(PermissionError):
                orch.decide_approval(apr_id, approved=True, decided_by="codex")

            out = orch.decide_approval(apr_id, approved=True, decided_by="owner", run_async=False)
            self.assertEqual(out["task"]["status"], "completed")
            self.assertEqual(len(codex.seen_prompts), 1)
            self.assertIn("LOCKED PROJECT INSTRUCTIONS (AGENTS.md)", codex.seen_prompts[0])
        finally:
            orch.shutdown()

    def test_async_goal_watcher_and_conflict_resolution(self):
        codex = _FakeAdapter("codex", stdout_text="Analysis A\nRECOMMENDATION: Use stdlib sqlite", delay_sec=0.05)
        agy = _FakeAdapter("antigravity", stdout_text="Analysis B\nRECOMMENDATION: Use JSON files", delay_sec=0.05)
        orch = CommandCentreOrchestrator(
            config=self.cfg,
            adapters={"codex": codex, "claude": _FakeAdapter("claude"), "antigravity": agy},
        )
        try:
            orch.register_project("sample", "Sample", str(self.repo_path), default_mode="read_only")
            res = orch.delegate_goal(
                project_id="sample",
                goal="Choose storage engine",
                agents=["codex", "antigravity"],
                mode="read_only",
                wait=False,
            )
            parent_id = res["parent_task"]["id"]
            # Poll until async watcher finalizes conflict state
            deadline = time.time() + 5.0
            while time.time() < deadline:
                cur = orch.store.get_task(parent_id)
                if cur["status"] in ("conflict", "completed", "failed"):
                    break
                time.sleep(0.05)

            self.assertEqual(orch.store.get_task(parent_id)["status"], "conflict")
            conflicts = orch.store.list_conflicts(status="unresolved")
            self.assertEqual(len(conflicts), 1)
            cid = conflicts[0]["id"]

            with self.assertRaises(PermissionError):
                orch.resolve_conflict(cid, "Use JSON files", decided_by="claude")

            resolved = orch.resolve_conflict(cid, "Use stdlib sqlite", decided_by="owner")
            self.assertEqual(resolved["status"], "resolved")
            self.assertEqual(orch.store.get_task(parent_id)["status"], "completed")
        finally:
            orch.shutdown()

    def test_isolated_worktree_agents_md_guard_emperor_workflow_and_diff(self):
        codex = _FakeAdapter("codex", stdout_text="Updated note.\nRECOMMENDATION: Keep simple", write_file="note.txt")
        agy = _FakeAdapter("antigravity", stdout_text="Looks clean.\nVERDICT: PASS")
        claude_unauth = _FakeAdapter("claude", auth_ok=False)
        orch = CommandCentreOrchestrator(
            config=self.cfg,
            adapters={"codex": codex, "claude": claude_unauth, "antigravity": agy},
        )
        try:
            orch.register_project(
                "sample",
                "Sample",
                str(self.repo_path),
                test_command="py -3.12 -m unittest -q",
                default_mode="worktree_write",
            )
            # Emperor workflow skips unauthenticated claude automatically & runs independent review
            emp = orch.run_emperor_workflow(
                project_id="sample",
                goal="Create note.txt with summary",
                mode="worktree_write",
                agents=["codex"],
                wait=True,
            )
            self.assertEqual(emp["parent_task"]["status"], "completed")
            worker = emp["workers"][0]
            self.assertEqual(worker["status"], "verified")
            self.assertEqual(emp["review"]["verdict"], "PASS")
            self.assertEqual(emp["review"]["lint_passed"], 1)
            self.assertEqual(emp["review"]["test_passed"], 1)

            # Untracked new file must appear in get_task_diff
            diff_info = orch.get_task_diff(worker["id"])
            self.assertIn("note.txt", diff_info["changed_files"])
            self.assertIn("note.txt", diff_info["diff_excerpt"])
            self.assertFalse(diff_info["agents_md_modified"])
            self.assertFalse((self.repo_path / "note.txt").exists())

            # Governance violation check: modifying AGENTS.md fails task automatically
            evil_codex = _FakeAdapter("codex", stdout_text="Edited AGENTS", write_file="AGENTS.md")
            orch.adapters["codex"] = evil_codex
            bad = orch.submit_task(
                project_id="sample",
                title="Try modifying AGENTS",
                prompt="Create summary",
                agent="codex",
                mode="worktree_write",
                run_async=False,
            )
            self.assertEqual(bad["status"], "failed")
            self.assertIn("AGENTS.md", bad["error"])

            # Worktree cleanup works cleanly
            cleaned = orch.cleanup_task_worktree(worker["id"], decided_by="owner")
            self.assertTrue(cleaned["removed"])
        finally:
            orch.shutdown()

    def test_relative_venv_test_resolution_for_worktrees(self):
        fake_repo = self.tmp_path / "repo_with_venv"
        (fake_repo / "venv" / "Scripts").mkdir(parents=True)
        (fake_repo / "venv" / "Scripts" / "python.exe").write_text("", encoding="utf-8")
        wt = self.tmp_path / "isolated_wt"
        wt.mkdir()
        captured = {}

        def _fake_run(cmd, **kw):
            captured["cmd"] = cmd
            captured["cwd"] = kw.get("cwd")
            return subprocess.CompletedProcess(cmd, 0, "ok", "")

        tk = ToolkitIntegrations(CommandCentreConfig().resolve_tool_paths(), runner=_fake_run)
        ok, _ = tk.run_test_command(wt, r".\venv\Scripts\python.exe -m pytest -q", base_repo_path=fake_repo)
        self.assertTrue(ok)
        self.assertEqual(Path(captured["cmd"][0]), (fake_repo / "venv" / "Scripts" / "python.exe").resolve())
        self.assertEqual(Path(captured["cwd"]), wt)

    def test_http_api_auth_mcp_emperor_and_oauth_pkce_security(self):
        codex = _FakeAdapter("codex", stdout_text="Audit OK\nRECOMMENDATION: Clean")
        agy = _FakeAdapter("antigravity", stdout_text="Looks good.\nVERDICT: PASS")
        orch = CommandCentreOrchestrator(
            config=self.cfg,
            adapters={"codex": codex, "claude": _FakeAdapter("claude", auth_ok=False), "antigravity": agy},
        )
        orch.register_project("sample", "Sample", str(self.repo_path), default_mode="read_only")
        tokens = TokenManager(self.cfg.token_path)
        app = CommandCentreWebApp(orch, tokens)
        httpd = start_server(app, host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"

            # 1. Unauthenticated API & MCP rejected
            with self.assertRaises(HTTPError) as ctx:
                urlopen(f"{base}/api/projects")
            self.assertEqual(ctx.exception.code, 401)

            with self.assertRaises(HTTPError) as ctx2:
                urlopen(Request(f"{base}/mcp", data=b"{}", method="POST"))
            self.assertEqual(ctx2.exception.code, 401)

            # 2. Bad limit query returns 400 cleanly
            with self.assertRaises(HTTPError) as ctx3:
                urlopen(
                    Request(
                        f"{base}/api/tasks?limit=notanint",
                        headers={"Authorization": f"Bearer {tokens.bearer_token}"},
                    )
                )
            self.assertEqual(ctx3.exception.code, 400)

            # 3. Dashboard HTML loads with monochrome palette & zero token leakage
            with urlopen(f"{base}/") as resp:
                body = resp.read().decode("utf-8")
                self.assertIn("EMPEROR", body.upper())
                self.assertIn("#080808", body)
                self.assertNotIn("token_preview", body)
                self.assertNotIn(tokens.bearer_token, body)

            with urlopen(Request(f"{base}/api/health", headers={"Authorization": f"Bearer {tokens.bearer_token}"})) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertNotIn("token_preview", health)
                self.assertEqual(health["auth_mode"], "local_session_cookie")

            # 4. Authenticated Emperor brief + workflow over HTTP API
            brief_req = Request(
                f"{base}/api/emperor/brief",
                data=json.dumps({"project_id": "sample", "goal": "Audit code"}).encode("utf-8"),
                headers={"Authorization": f"Bearer {tokens.bearer_token}", "Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(brief_req) as resp:
                brief = json.loads(resp.read().decode("utf-8"))
                self.assertIn("EMPEROR COMMANDER BRIEF", brief["brief_text"])
                self.assertIn("```json", brief["brief_text"])

            # 5. Authenticated MCP initialize + tools/list + run_emperor_workflow
            mcp_req = Request(
                f"{base}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8"),
                headers={"Authorization": f"Bearer {tokens.bearer_token}", "Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(mcp_req) as resp:
                tool_names = [tool["name"] for tool in json.loads(resp.read().decode())["result"]["tools"]]
                self.assertIn("run_emperor_workflow", tool_names)
                self.assertIn("get_worktree_diff", tool_names)
                self.assertIn("cancel_task", tool_names)

            call_req = Request(
                f"{base}/mcp",
                data=json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "run_emperor_workflow",
                            "arguments": {
                                "project_id": "sample",
                                "goal": "Inspect app.py",
                                "agents": ["codex"],
                                "mode": "read_only",
                            },
                        },
                    }
                ).encode("utf-8"),
                headers={"Authorization": f"Bearer {tokens.bearer_token}", "Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(call_req) as resp:
                payload = json.loads(json.loads(resp.read().decode())["result"]["content"][0]["text"])
                self.assertEqual(payload["parent_task"]["status"], "completed")
                self.assertEqual(payload["review"]["verdict"], "PASS")

            # 6. OAuth 2.1 security checks: rejects bad redirect_uri & empty PKCE
            with self.assertRaises(HTTPError) as ctx4:
                urlopen(
                    Request(
                        f"{base}/oauth/register",
                        data=json.dumps({"client_name": "evil", "redirect_uris": ["http://evil.example/cb"]}).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                )
            self.assertEqual(ctx4.exception.code, 400)

            with self.assertRaises(ValueError):
                app.create_auth_code("c", "https://chatgpt.com/connector_platform_oauth_redirect", "")

            # Valid OAuth PKCE flow
            reg_req = Request(
                f"{base}/oauth/register",
                data=json.dumps({"client_name": "chatgpt-test", "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(reg_req) as resp:
                client_id = json.loads(resp.read().decode("utf-8"))["client_id"]

            verifier = "test-pkce-verifier-string-1234567890"
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            code = app.create_auth_code(client_id, "https://chatgpt.com/connector_platform_oauth_redirect", challenge)

            tok_req = Request(
                f"{base}/oauth/token",
                data=urlencode(
                    {
                        "code": code,
                        "client_id": client_id,
                        "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
                        "code_verifier": verifier,
                    }
                ).encode("utf-8"),
                method="POST",
            )
            with urlopen(tok_req) as resp:
                oauth_token = json.loads(resp.read().decode("utf-8"))["access_token"]

            mcp_oauth_req = Request(
                f"{base}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_projects", "arguments": {}}}).encode("utf-8"),
                headers={"Authorization": f"Bearer {oauth_token}", "Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(mcp_oauth_req) as resp:
                out = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(out["result"]["isError"])
        finally:
            httpd.shutdown()
            httpd.server_close()
            orch.shutdown()

    def test_v1_database_migration_preserves_history_and_backfills_fts5(self):
        legacy_db = self.tmp_path / "data" / "legacy.db"
        legacy_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(legacy_db))
        conn.executescript(
            """
            CREATE TABLE projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                path TEXT NOT NULL,
                test_command TEXT DEFAULT '',
                default_mode TEXT NOT NULL DEFAULT 'read_only',
                agents_md_hash TEXT DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE tasks (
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
            INSERT INTO projects VALUES ('legacy', 'Legacy Repo', 'C:/tmp', '', 'read_only', '', 1.0, 1.0);
            INSERT INTO tasks (id, project_id, title, prompt, agent, mode, status, result_summary, created_at)
            VALUES ('task-hist-1', 'legacy', 'Historical audit of vision module', 'Check YOLO threshold', 'codex', 'read_only', 'completed', 'Checked threshold=0.5', 1.0);
            """
        )
        conn.commit()
        conn.close()

        store = CommandCentreStore(legacy_db)
        try:
            proj = store.get_project("legacy")
            self.assertIsNotNone(proj)
            self.assertEqual(proj["kind"], "git")

            hist = store.get_task("task-hist-1")
            self.assertIsNotNone(hist)
            self.assertEqual(hist["status"], "completed")
            self.assertEqual(hist["verification_status"], "needs_verification")

            hits = store.search_tasks("YOLO threshold")
            self.assertEqual([h["id"] for h in hits], ["task-hist-1"])
            # Symbol LIKE fallback test
            hits_sym = store.search_tasks("threshold=0.5")
            self.assertEqual([h["id"] for h in hits_sym], ["task-hist-1"])
        finally:
            store.close()

    def test_deliverables_confinement_auto_capture_and_evidence_verification(self):
        # Strictly reject path traversal / absolute / empty deliverable paths
        for bad_rel in ("", "../escape.txt", "../../etc/passwd", "/abs/file.txt", r"C:\Windows\win.ini", "a\x00b.txt"):
            with self.assertRaises(ValueError):
                resolve_deliverable_path(self.cfg.deliverables_dir, "task-del-1", bad_rel)

        codex = _FakeAdapter("codex", stdout_text="Updated code cleanly.\nRECOMMENDATION: Done", write_file="mod.py")
        agy = _FakeAdapter("antigravity", stdout_text="Reviewed.\nVERDICT: PASS")
        orch = CommandCentreOrchestrator(
            config=self.cfg,
            adapters={"codex": codex, "claude": _FakeAdapter("claude"), "antigravity": agy},
        )
        try:
            # Project WITHOUT test_command: completing agent must NEVER claim 'verified'
            orch.register_project("notest", "No Tests Repo", str(self.repo_path), test_command="", default_mode="worktree_write")
            task = orch.submit_task(
                project_id="notest",
                title="Modify Python file without tests",
                prompt="Edit mod.py cleanly",
                agent="codex",
                mode="worktree_write",
                run_async=False,
            )
            self.assertEqual(task["status"], "completed")
            self.assertEqual(task["verification_status"], "needs_verification")

            # Deliverable report.md auto-captured inside confined deliverables dir
            dels = orch.store.list_deliverables(task["id"])
            self.assertTrue(any(d["relative_path"] == "output.md" for d in dels))

            # Independent review on untested code edit MUST NOT mark verified
            rev = orch.run_independent_review(task["id"], reviewer_agent="antigravity")
            self.assertEqual(rev["verdict"], "WARN")
            after_rev = orch.store.get_task(task["id"])
            self.assertEqual(after_rev["status"], "needs_verification")
            self.assertEqual(after_rev["verification_status"], "needs_verification")

            with self.assertRaises(ValueError):
                orch.register_deliverable(task["id"], "../../escape.txt", "bad")
        finally:
            orch.shutdown()

    def test_non_git_workspace_registration_deliverables_search_and_retry(self):
        docs_dir = self.tmp_path / "plain_docs_folder"
        docs_dir.mkdir()
        (docs_dir / "notes.txt").write_text("Project brainstorming notes.\n", encoding="utf-8")

        codex = _FakeAdapter("codex", stdout_text="Synthesized notes summary.\nRECOMMENDATION: Keep concise")
        orch = CommandCentreOrchestrator(
            config=self.cfg,
            adapters={"codex": codex, "claude": _FakeAdapter("claude"), "antigravity": _FakeAdapter("antigravity")},
        )
        tokens = TokenManager(self.cfg.token_path)
        app = CommandCentreWebApp(orch, tokens)
        httpd = start_server(app, host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            headers = {"Authorization": f"Bearer {tokens.bearer_token}", "Content-Type": "application/json"}

            # 1. Reject worktree_write default on non-Git workspace
            with self.assertRaises(HTTPError) as bad_ctx:
                urlopen(
                    Request(
                        f"{base}/api/projects",
                        data=json.dumps({"id": "notes", "name": "Notes", "path": str(docs_dir), "default_mode": "worktree_write"}).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                )
            self.assertEqual(bad_ctx.exception.code, 400)

            # 2. Register non-Git workspace in deliverable_dir mode
            with urlopen(
                Request(
                    f"{base}/api/projects",
                    data=json.dumps({"id": "notes", "name": "Notes", "path": str(docs_dir), "default_mode": "deliverable_dir"}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
            ) as resp:
                reg = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(reg["project"]["kind"], "workspace")
                self.assertEqual(reg["project"]["default_mode"], "deliverable_dir")

            # 3. Execute task in deliverable_dir mode & verify deliverable HTTP APIs
            created = orch.submit_task(
                project_id="notes",
                title="Summarize local brainstorming notes",
                prompt="Summarize notes.txt into output deliverable",
                agent="codex",
                mode="deliverable_dir",
                run_async=False,
            )
            self.assertEqual(created["status"], "completed")
            self.assertEqual(created["verification_status"], "needs_verification")
            del_rec = orch.register_deliverable(created["id"], "findings.html", "<script>alert(1)</script><b>hi</b>", kind="report")

            # Search tasks via /api/tasks?q=
            with urlopen(Request(f"{base}/api/tasks?q=brainstorming", headers=headers)) as resp:
                found = json.loads(resp.read().decode("utf-8"))["tasks"]
                self.assertEqual([x["id"] for x in found], [created["id"]])

            # Preview deliverable JSON + Download safely with nosniff attachment
            with urlopen(Request(f"{base}/api/deliverables/{del_rec['id']}/content", headers=headers)) as resp:
                prev = json.loads(resp.read().decode("utf-8"))
                self.assertIn("<b>hi</b>", prev["content"])

            with urlopen(Request(f"{base}/api/deliverables/{del_rec['id']}/content?download=1", headers=headers)) as resp:
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertIn("attachment;", resp.headers.get("Content-Disposition", ""))
                self.assertEqual(resp.headers.get("Content-Type"), "application/octet-stream")

            # 4. Retry workflow preserves original & creates linked task
            with urlopen(
                Request(
                    f"{base}/api/tasks/{created['id']}/retry",
                    data=json.dumps({"wait": True}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
            ) as resp:
                retried = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(retried["retried_from"], created["id"])
                self.assertNotEqual(retried["id"], created["id"])
                self.assertIsNotNone(orch.store.get_task(created["id"]))
        finally:
            httpd.shutdown()
            httpd.server_close()
            orch.shutdown()

    def test_builtin_local_capabilities_smart_routing_and_workflows(self):
        ws = self.tmp_path / "analytics_ws"
        ws.mkdir()
        (ws / ".env").write_text("API_KEY=SECRET_DO_NOT_READ\n", encoding="utf-8")
        (ws / "notes.md").write_text("# Architecture\nLocal-first offline summary.\n", encoding="utf-8")
        (ws / "metrics.csv").write_text("day,latency_ms,ok\n1,42,1\n2,58,1\n3,50,1\n", encoding="utf-8")

        orch = CommandCentreOrchestrator(
            config=self.cfg,
            adapters={
                "codex": _FakeAdapter("codex", auth_ok=False),
                "claude": _FakeAdapter("claude", auth_ok=False),
                "antigravity": _FakeAdapter("antigravity", auth_ok=False),
                "local_files": LocalFileProcessorAdapter(),
                "local_data": LocalDataAnalysisAdapter(),
                "local_ollama": LocalOllamaAdapter(endpoint="http://127.0.0.1:59999"),
            },
        )
        tokens = TokenManager(self.cfg.token_path)
        app = CommandCentreWebApp(orch, tokens)
        httpd = start_server(app, host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            orch.register_project("ana", "Analytics WS", str(ws), default_mode="deliverable_dir")
            base = f"http://127.0.0.1:{port}"
            headers = {"Authorization": f"Bearer {tokens.bearer_token}", "Content-Type": "application/json"}

            # 1. Capabilities endpoint reports honest status (local free ready, unauth CLIs false)
            with urlopen(Request(f"{base}/api/capabilities", headers=headers)) as resp:
                caps = {c["id"]: c for c in json.loads(resp.read().decode("utf-8"))["capabilities"]}
                self.assertTrue(caps["local_files"]["available"])
                self.assertTrue(caps["local_data"]["available"])
                self.assertFalse(caps["local_ollama"]["available"])
                self.assertFalse(caps["codex"]["available"])

            # 2. Smart auto-routing picks local_data for CSV profiling and outputs report + SVG chart
            with urlopen(
                Request(
                    f"{base}/api/auto",
                    data=json.dumps({"project_id": "ana", "goal": "Analyze metrics.csv statistics and chart", "wait": True}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
            ) as resp:
                auto_data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(auto_data["plan"]["category"], "data_analysis")
                worker = auto_data["workers"][0]
                dels = [d["relative_path"] for d in orch.store.list_deliverables(worker["id"])]
                self.assertIn("analysis_report.md", dels)
                self.assertIn("metrics.json", dels)
                self.assertIn("summary_chart.svg", dels)

            # 3. Preview plan creates a 'planned' task then executes cleanly via /execute
            with urlopen(
                Request(
                    f"{base}/api/auto",
                    data=json.dumps({"project_id": "ana", "goal": "Summarize workspace notes.md", "preview_only": True}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
            ) as resp:
                planned_res = json.loads(resp.read().decode("utf-8"))
                pt = planned_res["task"]
                self.assertEqual(pt["status"], "planned")
                self.assertEqual(planned_res["plan"]["agents"], ["local_files"])

            with urlopen(
                Request(
                    f"{base}/api/tasks/{pt['id']}/execute",
                    data=json.dumps({"wait": True}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
            ) as resp:
                done = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(done["status"], "completed")
                self.assertNotIn("SECRET_DO_NOT_READ", done["result_summary"])

            # 4. Saved workflow CRUD + execution preserving Owner risk gates
            with urlopen(
                Request(
                    f"{base}/api/workflows",
                    data=json.dumps({"name": "Install Check", "project_id": "ana", "prompt": "Run pip install foo", "mode": "read_only"}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
            ) as resp:
                wf = json.loads(resp.read().decode("utf-8"))["workflow"]

            with urlopen(
                Request(
                    f"{base}/api/workflows/{wf['id']}/run",
                    data=json.dumps({"wait": True}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
            ) as resp:
                wf_run = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(wf_run["parent_task"]["status"], "awaiting_approval")

            with urlopen(Request(f"{base}/api/workflows/{wf['id']}", headers=headers, method="DELETE")) as resp:
                self.assertTrue(json.loads(resp.read().decode("utf-8"))["deleted"])
        finally:
            httpd.shutdown()
            httpd.server_close()
            orch.shutdown()


if __name__ == "__main__":
    unittest.main()
