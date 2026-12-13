from concurrent.futures import Future, ThreadPoolExecutor
import hashlib
import mimetypes
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional, Union
import uuid

from command_centre.adapters import (
    AdapterResult,
    AntigravityAdapter,
    BaseAgentAdapter,
    ClaudeAdapter,
    CodexAdapter,
    ToolkitIntegrations,
)
from command_centre.capabilities import (
    CapabilityRegistry,
    LocalDataAnalysisAdapter,
    LocalFileProcessorAdapter,
    LocalOllamaAdapter,
)
from command_centre.config import CommandCentreConfig
from command_centre.security import (
    evaluate_action_risk,
    resolve_deliverable_path,
    resolve_safe_subpath,
)
from command_centre.storage import CommandCentreStore
from command_centre.worktree_manager import (
    GitWorktreeManager,
    build_governed_prompt,
    read_project_instructions,
)


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _normalize_choice_signature(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return " ".join(cleaned.split())


class CommandCentreOrchestrator:
    """
    Execution Headquarters coordinating Emperor/Commander strategic delegation across
    subordinate Codex, Claude Code, and Antigravity CLIs with isolated worktrees,
    conflict detection, owner approvals, and independent verification.
    """

    def __init__(
        self,
        config: Optional[CommandCentreConfig] = None,
        store: Optional[CommandCentreStore] = None,
        adapters: Optional[Dict[str, BaseAgentAdapter]] = None,
        toolkit: Optional[ToolkitIntegrations] = None,
        worktree_manager: Optional[GitWorktreeManager] = None,
    ):
        self.config = config if config is not None else CommandCentreConfig()
        self.config.ensure_dirs()
        self.tool_paths = self.config.resolve_tool_paths()

        self.store = store if store is not None else CommandCentreStore(self.config.db_path)
        self.store.recover_orphaned_tasks()

        self.worktrees = (
            worktree_manager
            if worktree_manager is not None
            else GitWorktreeManager(
                worktrees_root=self.config.worktrees_dir,
                git_exe=self.tool_paths["git"],
            )
        )
        self.toolkit = (
            toolkit if toolkit is not None else ToolkitIntegrations(tool_paths=self.tool_paths)
        )
        self.adapters: Dict[str, BaseAgentAdapter] = (
            adapters
            if adapters is not None
            else {
                "codex": CodexAdapter(
                    self.tool_paths["codex"], timeout_sec=self.config.max_task_timeout_sec
                ),
                "claude": ClaudeAdapter(
                    self.tool_paths["claude"], timeout_sec=self.config.max_task_timeout_sec
                ),
                "antigravity": AntigravityAdapter(
                    self.tool_paths["agy"], timeout_sec=self.config.max_task_timeout_sec
                ),
                "local_files": LocalFileProcessorAdapter(timeout_sec=60),
                "local_data": LocalDataAnalysisAdapter(timeout_sec=60),
                "local_ollama": LocalOllamaAdapter(
                    self.tool_paths["ollama"], timeout_sec=self.config.max_task_timeout_sec
                ),
            }
        )
        self.registry = CapabilityRegistry(self.adapters)

        self._pool = ThreadPoolExecutor(
            max_workers=max(1, min(3, int(self.config.max_concurrent_agents))),
            thread_name_prefix="cc-agent",
        )
        self._futures_lock = threading.RLock()
        self._futures: Dict[str, Future] = {}
        self._watcher_threads: List[threading.Thread] = []

        self._register_default_projects()

    def _register_default_projects(self) -> None:
        for pid, meta in self.config.default_projects.items():
            p = Path(meta["path"])
            if p.exists():
                _, digest = read_project_instructions(p)
                proj_kind = "git" if self.worktrees.is_git_repo(p) else "workspace"
                self.store.upsert_project(
                    project_id=pid,
                    name=meta["name"],
                    path=str(p),
                    test_command=meta.get("test_command", ""),
                    default_mode=meta.get("default_mode", "read_only"),
                    agents_md_hash=digest,
                    kind=proj_kind,
                )

    def register_project(
        self,
        project_id: str,
        name: str,
        path: str,
        test_command: str = "",
        default_mode: str = "read_only",
        kind: Optional[str] = None,
        description: str = "",
    ) -> Dict[str, Any]:
        clean_id = re.sub(r"[^a-zA-Z0-9_-]", "-", (project_id or "").strip().lower()).strip("-")
        if not clean_id:
            raise ValueError("Valid project_id is required.")
        p = Path(path).resolve()
        if not p.exists() or not p.is_dir():
            raise ValueError(f"Project directory does not exist: {p}")
        if default_mode not in ("read_only", "worktree_write", "deliverable_dir"):
            raise ValueError("default_mode must be 'read_only', 'deliverable_dir', or 'worktree_write'.")
        is_git = self.worktrees.is_git_repo(p)
        resolved_kind = kind or ("git" if is_git else "workspace")
        if resolved_kind != "git" and default_mode == "worktree_write":
            raise ValueError(
                "Non-Git workspaces cannot use 'worktree_write'; use 'read_only' or 'deliverable_dir'."
            )
        _, digest = read_project_instructions(p)
        return self.store.upsert_project(
            project_id=clean_id,
            name=(name or clean_id).strip(),
            path=str(p),
            test_command=test_command.strip(),
            default_mode=default_mode,
            agents_md_hash=digest,
            kind=resolved_kind,
            description=(description or "").strip(),
        )

    def get_project_context(self, project_id: str) -> Dict[str, Any]:
        proj = self.store.get_project(project_id)
        if not proj:
            raise ValueError(f"Unknown project '{project_id}'.")
        p = Path(proj["path"])
        agents_md, digest = read_project_instructions(p)
        beads_state = self.toolkit.read_beads_ready(p)
        return {
            "project": proj,
            "agents_md_present": bool(agents_md),
            "agents_md_hash": digest,
            "agents_md": agents_md,
            "beads": beads_state,
        }

    def probe_agents(self) -> List[Dict[str, str]]:
        return [adapter.probe() for adapter in self.adapters.values()]

    def _pick_ready_reviewer(self, exclude_agent: str) -> str:
        probes = {p["agent"]: p for p in self.probe_agents()}
        for candidate in ("codex", "antigravity", "claude", "local_ollama", "local_files"):
            if candidate != exclude_agent and candidate in self.adapters:
                info = probes.get(candidate, {})
                if info.get("available") == "true":
                    return candidate
        for candidate in ("codex", "antigravity", "claude", "local_files"):
            if candidate != exclude_agent and candidate in self.adapters:
                return candidate
        return exclude_agent

    def list_capabilities(self) -> List[Dict[str, Any]]:
        return self.registry.list_capabilities(self.probe_agents())

    def plan_objective(
        self,
        *,
        project_id: str,
        goal: str,
        mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        proj = self.store.get_project(project_id)
        if not proj:
            raise ValueError(f"Unknown project '{project_id}'.")
        if not goal or not goal.strip():
            raise ValueError("Goal description is required.")
        probes = self.probe_agents()
        return self.registry.route_objective(goal, proj, probes, requested_mode=mode)

    def smart_run(
        self,
        *,
        project_id: str,
        goal: str,
        mode: Optional[str] = None,
        preview_only: bool = False,
        wait: bool = True,
    ) -> Dict[str, Any]:
        plan = self.plan_objective(project_id=project_id, goal=goal, mode=mode)
        if preview_only:
            step = plan["tasks_plan"][0]
            task = self.submit_task(
                project_id=project_id,
                title=step["title"],
                prompt=step["prompt"],
                agent=step["agent"],
                mode=step["mode"],
                role=step.get("role", "specialist"),
                auto_execute=False,
            )
            self.store.add_log(
                task["id"],
                f"Auto-planned ({plan['category']}): {plan['reason']}",
            )
            return {"plan": plan, "parent_task": None, "task": task, "workers": [task]}

        wf = self.run_emperor_workflow(
            project_id=project_id,
            goal=goal,
            mode=plan["mode"],
            tasks_plan=plan["tasks_plan"],
            wait=wait,
        )
        return {**wf, "plan": plan}

    def create_workflow_template(
        self,
        *,
        name: str,
        project_id: str,
        prompt: str,
        mode: str = "read_only",
        agent: str = "",
        description: str = "",
    ) -> Dict[str, Any]:
        if not self.store.get_project(project_id):
            raise ValueError(f"Unknown project '{project_id}'.")
        if not name.strip() or not prompt.strip():
            raise ValueError("Workflow name and prompt are required.")
        if mode not in ("read_only", "deliverable_dir", "worktree_write"):
            raise ValueError("Invalid workflow execution mode.")
        if agent and agent not in self.adapters:
            raise ValueError(f"Unsupported agent '{agent}'.")
        return self.store.create_workflow(
            workflow_id=_new_id("wf"),
            name=name.strip(),
            project_id=project_id,
            prompt=prompt.strip(),
            mode=mode,
            agent=agent.strip(),
            description=description.strip(),
        )

    def run_workflow_template(self, workflow_id: str, wait: bool = False) -> Dict[str, Any]:
        wf = self.store.get_workflow(workflow_id)
        if not wf:
            raise ValueError(f"Unknown workflow '{workflow_id}'.")
        self.store.touch_workflow(workflow_id)
        if wf.get("agent"):
            return self.submit_task(
                project_id=wf["project_id"],
                title=wf["name"],
                prompt=wf["prompt"],
                agent=wf["agent"],
                mode=wf["mode"],
                role="automation",
                run_async=not wait,
            )
        return self.smart_run(
            project_id=wf["project_id"],
            goal=wf["prompt"],
            mode=wf["mode"],
            wait=wait,
        )

    def _prepare_deliverables_dir(self, task_id: str) -> Path:
        task_dir = resolve_safe_subpath(self.config.deliverables_dir, task_id)
        task_dir.mkdir(parents=True, exist_ok=True)
        return task_dir

    def register_deliverable(
        self,
        task_id: str,
        relative_path: str,
        content: Union[str, bytes],
        kind: str = "report",
        title: str = "",
    ) -> Dict[str, Any]:
        if not self.store.get_task(task_id):
            raise ValueError(f"Unknown task '{task_id}'.")
        target = resolve_deliverable_path(self.config.deliverables_dir, task_id, relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = content.encode("utf-8") if isinstance(content, str) else content
        target.write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        mime, _ = mimetypes.guess_type(str(target))
        rel_clean = target.relative_to(
            resolve_safe_subpath(self.config.deliverables_dir, task_id)
        ).as_posix()
        return self.store.add_deliverable(
            deliverable_id=_new_id("del"),
            task_id=task_id,
            kind=kind,
            title=title or target.name,
            relative_path=rel_clean,
            full_path=str(target),
            mime_type=mime or "text/plain",
            size_bytes=len(raw),
            sha256=sha,
        )

    def read_deliverable_content(self, deliverable_id: str, max_bytes: int = 200_000) -> Dict[str, Any]:
        item = self.store.get_deliverable(deliverable_id)
        if not item:
            raise ValueError(f"Unknown deliverable '{deliverable_id}'.")
        # Re-verify confinement against deliverables_dir before reading any bytes
        target = resolve_deliverable_path(
            self.config.deliverables_dir, item["task_id"], item["relative_path"]
        )
        if not target.is_file():
            raise ValueError(f"Deliverable file missing on disk: {item['relative_path']}")
        raw = target.read_bytes()
        truncated = len(raw) > max_bytes
        text_preview = raw[:max_bytes].decode("utf-8", errors="replace")
        return {
            "deliverable": item,
            "content": text_preview,
            "truncated": truncated,
            "raw_bytes": raw,
        }

    def _collect_task_deliverables(
        self, task_id: str, task_del_dir: Path, stdout_text: str
    ) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        base_resolved = resolve_safe_subpath(self.config.deliverables_dir, task_id)
        if base_resolved.exists():
            for fp in sorted(base_resolved.rglob("*")):
                if not fp.is_file():
                    continue
                rel = fp.relative_to(base_resolved).as_posix()
                try:
                    safe_fp = resolve_deliverable_path(self.config.deliverables_dir, task_id, rel)
                except ValueError:
                    continue
                raw = safe_fp.read_bytes()
                sha = hashlib.sha256(raw).hexdigest()
                mime, _ = mimetypes.guess_type(str(safe_fp))
                collected.append(
                    self.store.add_deliverable(
                        deliverable_id=_new_id("del"),
                        task_id=task_id,
                        kind="artifact" if rel != "output.md" else "report",
                        title=safe_fp.name,
                        relative_path=rel,
                        full_path=str(safe_fp),
                        mime_type=mime or "application/octet-stream",
                        size_bytes=len(raw),
                        sha256=sha,
                    )
                )
        out_clean = (stdout_text or "").strip()
        if out_clean and not (base_resolved / "output.md").exists():
            collected.append(
                self.register_deliverable(
                    task_id=task_id,
                    relative_path="output.md",
                    content=out_clean + "\n",
                    kind="report",
                    title="Agent Report (output.md)",
                )
            )
        return collected

    def submit_task(
        self,
        *,
        project_id: str,
        title: str,
        prompt: str,
        agent: str,
        mode: str = "read_only",
        role: str = "worker",
        parent_task_id: Optional[str] = None,
        run_async: bool = True,
        auto_execute: bool = True,
        retried_from: str = "",
    ) -> Dict[str, Any]:
        if agent not in self.adapters:
            raise ValueError(f"Unsupported agent '{agent}'. Expected one of {sorted(self.adapters)}.")
        if mode not in ("read_only", "worktree_write", "deliverable_dir"):
            raise ValueError("mode must be 'read_only', 'deliverable_dir', or 'worktree_write'.")

        proj = self.store.get_project(project_id)
        if not proj:
            raise ValueError(f"Unknown project '{project_id}'.")

        task_id = _new_id("task")
        log_path = self.config.logs_dir / f"{task_id}.log"
        del_dir = self._prepare_deliverables_dir(task_id)

        risk = evaluate_action_risk(
            prompt=prompt,
            mode=mode,
            allow_worktree_writes=(proj.get("default_mode") == "worktree_write"),
            allow_deliverable_writes=True,
        )
        if risk.requires_approval:
            initial_status = "awaiting_approval"
        elif not auto_execute:
            initial_status = "planned"
        else:
            initial_status = "queued"

        task = self.store.create_task(
            {
                "id": task_id,
                "parent_task_id": parent_task_id,
                "project_id": project_id,
                "title": title,
                "prompt": prompt,
                "agent": agent,
                "mode": mode,
                "role": role,
                "status": initial_status,
                "verification_status": "unverified",
                "retried_from": retried_from,
                "deliverables_dir": str(del_dir),
                "log_file": str(log_path),
            }
        )
        msg_extra = f" (retried from {retried_from})" if retried_from else ""
        self.store.add_log(
            task_id,
            f"Task created for agent='{agent}', mode='{mode}', status='{initial_status}'{msg_extra}.",
        )

        if risk.requires_approval:
            apr_id = _new_id("apr")
            approval = self.store.create_approval(
                approval_id=apr_id,
                task_id=task_id,
                category=risk.category or "restricted_action",
                reason=risk.reason or "Action requires explicit owner confirmation.",
                action_summary=f"{agent} ({mode}): {title}",
                requested_by="orchestrator",
            )
            self.store.add_log(
                task_id,
                f"Blocked awaiting Owner approval ({apr_id}): {risk.category} - {risk.reason}",
                level="WARN",
            )
            task = self.store.get_task(task_id) or task
            task["approval"] = approval
            return task

        if not auto_execute:
            return task

        if run_async:
            fut = self._pool.submit(self._execute_task, task_id)
            with self._futures_lock:
                self._futures[task_id] = fut
            return self.store.get_task(task_id) or task

        return self._execute_task(task_id)

    def execute_planned_task(self, task_id: str, run_async: bool = True) -> Dict[str, Any]:
        task = self.store.get_task(task_id)
        if not task:
            raise ValueError(f"Unknown task '{task_id}'.")
        if task["status"] != "planned":
            raise ValueError(f"Task '{task_id}' is '{task['status']}', not 'planned'.")
        self.store.update_task(task_id, status="queued")
        self.store.add_log(task_id, "Planned task queued for execution.")
        if run_async:
            fut = self._pool.submit(self._execute_task, task_id)
            with self._futures_lock:
                self._futures[task_id] = fut
            return self.store.get_task(task_id) or task
        return self._execute_task(task_id)

    def retry_task(
        self,
        task_id: str,
        *,
        mode: Optional[str] = None,
        agent: Optional[str] = None,
        run_async: bool = True,
    ) -> Dict[str, Any]:
        orig = self.store.get_task(task_id)
        if not orig:
            raise ValueError(f"Unknown task '{task_id}'.")
        if orig["status"] in ("queued", "running"):
            raise ValueError("Cannot retry a task that is currently active.")
        chosen_agent = agent or orig["agent"]
        if chosen_agent not in self.adapters:
            chosen_agent = self._pick_ready_reviewer("") if self.adapters else orig["agent"]
        return self.submit_task(
            project_id=orig["project_id"],
            title=orig["title"],
            prompt=orig["prompt"],
            agent=chosen_agent,
            mode=mode or orig["mode"],
            role=orig.get("role") or "worker",
            parent_task_id=None,
            run_async=run_async,
            retried_from=task_id,
        )

    def decide_approval(
        self,
        approval_id: str,
        approved: bool,
        decided_by: str = "owner",
        note: str = "",
        run_async: bool = False,
    ) -> Dict[str, Any]:
        if decided_by != "owner":
            raise PermissionError("Only the Owner can approve or deny restricted actions.")

        apr = self.store.get_approval(approval_id)
        if not apr:
            raise ValueError(f"Unknown approval '{approval_id}'.")
        if apr["status"] != "pending":
            raise ValueError(f"Approval '{approval_id}' is already {apr['status']}.")

        updated_apr = self.store.decide_approval(
            approval_id, approved=approved, decided_by="owner", note=note
        )
        task_id = apr["task_id"]

        if not approved:
            task = self.store.update_task(
                task_id,
                status="cancelled",
                error=f"Denied by owner ({note or 'no reason given'}).",
                finished_at=time.time(),
            )
            self.store.add_log(task_id, f"Approval {approval_id} denied by owner.", level="WARN")
            if task and task.get("parent_task_id"):
                self._refresh_parent_if_all_settled(task["parent_task_id"])
            return {"approval": updated_apr, "task": task}

        self.store.update_task(task_id, status="queued")
        self.store.add_log(task_id, f"Approval {approval_id} granted by owner. Dispatching task.")
        if run_async:
            fut = self._pool.submit(self._execute_task, task_id)
            with self._futures_lock:
                self._futures[task_id] = fut
        else:
            self._execute_task(task_id)
        return {"approval": updated_apr, "task": self.store.get_task(task_id)}

    def _refresh_parent_if_all_settled(self, parent_task_id: str) -> None:
        parent = self.store.get_task(parent_task_id)
        if not parent:
            return
        children = self.store.list_tasks(limit=100, parent_task_id=parent_task_id)
        if not children:
            return
        active = {"queued", "running", "awaiting_approval", "reviewing"}
        if any(c["status"] in active for c in children):
            return
        all_ok = all(c["status"] in ("completed", "verified") for c in children)
        any_cancelled = all(c["status"] == "cancelled" for c in children)
        new_status = "cancelled" if any_cancelled else ("completed" if all_ok else "failed")
        self.store.update_task(
            parent_task_id,
            status=new_status,
            finished_at=time.time(),
        )

    def _execute_task(self, task_id: str) -> Dict[str, Any]:
        task = self.store.get_task(task_id)
        if not task:
            raise ValueError(f"Task '{task_id}' missing.")
        if task["status"] == "cancelled":
            return task

        proj = self.store.get_project(task["project_id"])
        if not proj:
            return self.store.update_task(  # type: ignore[return-value]
                task_id, status="failed", error="Project missing.", finished_at=time.time()
            )

        repo_path = Path(proj["path"])
        agents_md, _ = read_project_instructions(repo_path)
        workdir = repo_path
        branch_name = ""
        task_del_dir = self._prepare_deliverables_dir(task_id)

        self.store.update_task(
            task_id,
            status="running",
            deliverables_dir=str(task_del_dir),
            started_at=time.time(),
        )
        try:
            if task["mode"] == "worktree_write":
                if not self.worktrees.is_git_repo(repo_path):
                    raise RuntimeError(
                        "Git worktree writes require a Git repository; choose 'read_only' or 'deliverable_dir'."
                    )
                wt_info = self.worktrees.create_worktree(repo_path, task_id, task["agent"])
                workdir = wt_info.worktree_path
                branch_name = wt_info.branch_name
                self.store.update_task(
                    task_id, worktree_path=str(workdir), branch_name=branch_name
                )
                self.store.add_log(
                    task_id, f"Created isolated worktree at {workdir} (branch {branch_name})."
                )

            extra_ctx = (
                f"Deliverables output folder (write files ONLY inside this folder): {task_del_dir}"
                if task["mode"] == "deliverable_dir"
                else ""
            )
            adapter = self.adapters[task["agent"]]
            compact_argv = bool(getattr(adapter, "prefers_compact_argv", False))
            governed_prompt = build_governed_prompt(
                task_prompt=task["prompt"],
                project_name=proj["name"],
                role=task.get("role", "worker"),
                mode=task["mode"],
                agents_md_text=agents_md,
                extra_context=extra_ctx,
                compact_for_argv=compact_argv,
            )

            res: AdapterResult = adapter.execute(
                governed_prompt, workdir=workdir, mode=task["mode"], task_id=task_id
            )

            log_file = Path(task["log_file"])
            log_file.parent.mkdir(parents=True, exist_ok=True)
            log_file.write_text(
                f"CMD: {res.command_preview}\nEXIT: {res.exit_code}\n\n"
                f"=== STDOUT ===\n{res.stdout}\n\n=== STDERR ===\n{res.stderr}\n",
                encoding="utf-8",
            )

            if res.cancelled or (self.store.get_task(task_id) or {}).get("status") == "cancelled":
                self.store.add_log(task_id, "Task execution cancelled.", level="WARN")
                return self.store.update_task(  # type: ignore[return-value]
                    task_id,
                    status="cancelled",
                    exit_code=res.exit_code,
                    error="Task cancelled by request.",
                    finished_at=time.time(),
                )

            if res.auth_required:
                msg = f"{task['agent']} requires interactive authentication before running ({res.summary})."
                self.store.add_log(task_id, msg, level="WARN")
                return self.store.update_task(  # type: ignore[return-value]
                    task_id,
                    status="failed",
                    exit_code=res.exit_code,
                    result_summary=res.summary,
                    error=msg,
                    finished_at=time.time(),
                )

            # Enforce AGENTS.md immutability in isolated worktrees
            if task["mode"] == "worktree_write" and workdir != repo_path:
                diff_check = self.worktrees.inspect_changes(workdir)
                if diff_check.get("agents_md_modified"):
                    err_msg = "Governance violation: subordinate agent modified protected AGENTS.md."
                    self.store.add_log(task_id, err_msg, level="ERROR")
                    return self.store.update_task(  # type: ignore[return-value]
                        task_id,
                        status="failed",
                        exit_code=res.exit_code,
                        result_summary=res.summary,
                        error=err_msg,
                        finished_at=time.time(),
                    )

            if res.ok:
                self._collect_task_deliverables(task_id, task_del_dir, res.stdout or "")
                self.store.add_log(
                    task_id,
                    f"{task['agent']} finished execution (exit 0); verification pending objective review.",
                )
                return self.store.update_task(  # type: ignore[return-value]
                    task_id,
                    status="completed",
                    verification_status="needs_verification",
                    exit_code=res.exit_code,
                    result_summary=res.summary,
                    recommendation=res.recommendation,
                    finished_at=time.time(),
                )

            err_msg = (
                res.stderr.strip()
                or res.summary
                or f"{task['agent']} exited with code {res.exit_code}."
            )
            self.store.add_log(task_id, f"{task['agent']} failed: {err_msg}", level="ERROR")
            return self.store.update_task(  # type: ignore[return-value]
                task_id,
                status="failed",
                exit_code=res.exit_code,
                result_summary=res.summary,
                recommendation=res.recommendation,
                error=err_msg,
                finished_at=time.time(),
            )
        except Exception as exc:
            self.store.add_log(task_id, f"Orchestrator execution error: {exc}", level="ERROR")
            return self.store.update_task(  # type: ignore[return-value]
                task_id,
                status="failed",
                error=str(exc),
                finished_at=time.time(),
            )

    def _finalize_goal_after_workers(
        self,
        parent_id: str,
        project_id: str,
        goal: str,
        worker_ids: List[str],
        reviewer_agent: Optional[str] = None,
    ) -> Dict[str, Any]:
        for tid in worker_ids:
            with self._futures_lock:
                fut = self._futures.get(tid)
            if fut is not None:
                try:
                    fut.result()
                except Exception:
                    pass

        completed_workers = [self.store.get_task(tid) for tid in worker_ids]
        conflict = self._detect_and_record_conflict(
            parent_id, project_id, goal, [w for w in completed_workers if w]
        )
        if conflict is not None:
            self.store.update_task(
                parent_id,
                status="conflict",
                error="Conflicting agent recommendations or overlapping edits require Owner decision.",
                finished_at=time.time(),
            )
            return {
                "parent_task": self.store.get_task(parent_id),
                "workers": completed_workers,
                "conflict": conflict,
                "review": None,
            }

        review = None
        if reviewer_agent and completed_workers:
            primary = next(
                (w for w in completed_workers if w and w["status"] == "completed"), None
            )
            if primary is not None:
                rev_choice = (
                    reviewer_agent
                    if reviewer_agent != "auto"
                    else self._pick_ready_reviewer(primary["agent"])
                )
                review = self.run_independent_review(primary["id"], reviewer_agent=rev_choice)

        # Refresh worker list in case review upgraded status to verified
        completed_workers = [self.store.get_task(tid) for tid in worker_ids]
        all_ok = all(
            w and w["status"] in ("completed", "verified", "needs_verification") for w in completed_workers
        )
        parent_verif = (
            "verified"
            if (review and review.get("verdict") == "PASS")
            else ("failed" if not all_ok else "needs_verification")
        )
        review_note = ""
        if review:
            review_note = (
                f"\n\n[INDEPENDENT REVIEW ({review['reviewer_agent']})]: "
                f"verdict={review['verdict']} | lint_passed={review['lint_passed']} | test_passed={review['test_passed']}\n"
                f"{review['summary']}"
            )
        combined_summary = "\n\n".join(
            f"[{w['agent']}] ({w['status']}): {w['result_summary'] or w['error']}"
            for w in completed_workers
            if w
        ) + review_note

        self.store.update_task(
            parent_id,
            status="completed" if all_ok else "failed",
            verification_status=parent_verif,
            result_summary=combined_summary[:4000],
            finished_at=time.time(),
        )
        return {
            "parent_task": self.store.get_task(parent_id),
            "workers": completed_workers,
            "conflict": None,
            "review": review,
        }

    def delegate_goal(
        self,
        *,
        project_id: str,
        goal: str,
        agents: Optional[List[str]] = None,
        mode: str = "read_only",
        reviewer_agent: Optional[str] = None,
        wait: bool = True,
    ) -> Dict[str, Any]:
        """
        Delegate a strategic goal across subordinate agents in bounded parallel execution,
        detect conflicts cleanly even in async mode, and optionally run independent review.
        """
        chosen_agents = list(agents) if agents else ["codex", "antigravity"]
        for a in chosen_agents:
            if a not in self.adapters:
                raise ValueError(f"Unsupported agent '{a}'.")

        proj = self.store.get_project(project_id)
        if not proj:
            raise ValueError(f"Unknown project '{project_id}'.")

        parent_id = _new_id("goal")
        parent_task = self.store.create_task(
            {
                "id": parent_id,
                "project_id": project_id,
                "title": f"Commander Goal: {goal[:72]}",
                "prompt": goal,
                "agent": "commander",
                "mode": mode,
                "role": "coordinator",
                "status": "running",
            }
        )

        worker_tasks: List[Dict[str, Any]] = []
        for agent in chosen_agents:
            t = self.submit_task(
                project_id=project_id,
                title=f"[{agent}] {goal[:60]}",
                prompt=goal,
                agent=agent,
                mode=mode,
                role="specialist",
                parent_task_id=parent_id,
                run_async=True,
            )
            worker_tasks.append(t)

        if any(t["status"] == "awaiting_approval" for t in worker_tasks):
            self.store.update_task(parent_id, status="awaiting_approval")
            return {
                "parent_task": self.store.get_task(parent_id),
                "workers": [self.store.get_task(t["id"]) for t in worker_tasks],
                "conflict": None,
                "review": None,
            }

        worker_ids = [t["id"] for t in worker_tasks]
        if not wait:
            watcher = threading.Thread(
                target=self._finalize_goal_after_workers,
                args=(parent_id, project_id, goal, worker_ids, reviewer_agent),
                daemon=True,
                name=f"cc-watch-{parent_id}",
            )
            self._watcher_threads.append(watcher)
            watcher.start()
            return {
                "parent_task": parent_task,
                "workers": worker_tasks,
                "conflict": None,
                "review": None,
            }

        return self._finalize_goal_after_workers(
            parent_id, project_id, goal, worker_ids, reviewer_agent
        )

    def run_emperor_workflow(
        self,
        *,
        project_id: str,
        goal: str,
        mode: str = "read_only",
        tasks_plan: Optional[List[Dict[str, str]]] = None,
        agents: Optional[List[str]] = None,
        wait: bool = True,
    ) -> Dict[str, Any]:
        """
        Execute the full 14-step Emperor Workflow:
        Context read -> Task planning/assignment -> Parallel/Worktree execution ->
        Lint & Test checks -> Independent cross-agent review -> Conflict/Approval checks -> Deliverable report.
        """
        proj = self.store.get_project(project_id)
        if not proj:
            raise ValueError(f"Unknown project '{project_id}'.")
        if not goal or not goal.strip():
            raise ValueError("Goal description is required.")

        # Determine currently healthy & authenticated agents so we never rely blindly on unauthenticated CLIs
        if agents is None and not tasks_plan:
            probes = {p["agent"]: p for p in self.probe_agents()}
            ready = [
                name
                for name in ("codex", "antigravity", "claude")
                if probes.get(name, {}).get("available") == "true"
            ]
            chosen_agents = ready if ready else ["codex", "antigravity"]
        else:
            chosen_agents = list(agents) if agents else ["codex", "antigravity"]

        if tasks_plan:
            parent_id = _new_id("emp")
            parent_task = self.store.create_task(
                {
                    "id": parent_id,
                    "project_id": project_id,
                    "title": f"Emperor Workflow: {goal[:68]}",
                    "prompt": goal,
                    "agent": "commander",
                    "mode": mode,
                    "role": "emperor_plan",
                    "status": "running",
                }
            )
            worker_tasks: List[Dict[str, Any]] = []
            for step in tasks_plan:
                step_agent = str(step.get("agent") or chosen_agents[0])
                step_mode = str(step.get("mode") or mode)
                t = self.submit_task(
                    project_id=project_id,
                    title=str(step.get("title") or f"[{step_agent}] Plan step"),
                    prompt=str(step.get("prompt") or goal),
                    agent=step_agent,
                    mode=step_mode,
                    role=str(step.get("role") or "specialist"),
                    parent_task_id=parent_id,
                    run_async=True,
                )
                worker_tasks.append(t)

            if any(t["status"] == "awaiting_approval" for t in worker_tasks):
                self.store.update_task(parent_id, status="awaiting_approval")
                return {
                    "parent_task": self.store.get_task(parent_id),
                    "workers": [self.store.get_task(t["id"]) for t in worker_tasks],
                    "conflict": None,
                    "review": None,
                }

            worker_ids = [t["id"] for t in worker_tasks]
            if not wait:
                watcher = threading.Thread(
                    target=self._finalize_goal_after_workers,
                    args=(parent_id, project_id, goal, worker_ids, "auto"),
                    daemon=True,
                    name=f"cc-emp-{parent_id}",
                )
                self._watcher_threads.append(watcher)
                watcher.start()
                return {
                    "parent_task": parent_task,
                    "workers": worker_tasks,
                    "conflict": None,
                    "review": None,
                }
            return self._finalize_goal_after_workers(
                parent_id, project_id, goal, worker_ids, "auto"
            )

        return self.delegate_goal(
            project_id=project_id,
            goal=goal,
            agents=chosen_agents,
            mode=mode,
            reviewer_agent="auto",
            wait=wait,
        )

    def build_emperor_brief(self, project_id: str, goal: str = "") -> Dict[str, Any]:
        """Build a concise ChatGPT Strategic Commander context & prompt packet."""
        ctx = self.get_project_context(project_id)
        probes = self.probe_agents()
        recent = self.store.list_tasks(limit=8)
        approvals = self.store.list_approvals(status="pending")
        conflicts = self.store.list_conflicts(status="unresolved")

        ready_names = [p["agent"] for p in probes if p.get("available") == "true"]
        agents_lines = "\n".join(
            f"- {p['agent']}: available={p['available']} | auth={p.get('auth_status', 'unknown')} | version={p.get('version', '')}"
            for p in probes
        )
        rules_excerpt = (ctx.get("agents_md") or "")[:3000]
        ready_hint = ", ".join(ready_names) if ready_names else "none ready"
        brief_text = (
            f"=== EMPEROR COMMANDER BRIEF ({ctx['project']['name']}) ===\n"
            f"Project ID: {project_id}\n"
            f"Default Mode: {ctx['project']['default_mode']}\n"
            f"Ready Agents Now: {ready_hint}\n"
            f"Pending Approvals: {len(approvals)} | Unresolved Conflicts: {len(conflicts)}\n\n"
            f"Subordinate Agents:\n{agents_lines}\n\n"
            f"Locked Project Rules (AGENTS.md excerpt):\n{rules_excerpt}\n\n"
            f"Owner Goal:\n{goal.strip() or '(Describe your next software task here)'}\n\n"
            "Instructions for ChatGPT (Emperor):\n"
            f"1. Propose small, verifiable tasks assigning ONLY currently ready agents ({ready_hint}).\n"
            "2. Strictly respect AGENTS.md and Owner approval rules.\n"
            "3. End with one fenced ```json block (you can paste the whole reply back into Emperor):\n"
            "```json\n"
            '[{"title": "...", "agent": "codex", "mode": "read_only", "prompt": "..."}]\n'
            "```"
        )
        return {
            "project_id": project_id,
            "agents": probes,
            "recent_tasks_count": len(recent),
            "brief_text": brief_text,
        }

    def _detect_and_record_conflict(
        self,
        parent_task_id: str,
        project_id: str,
        goal: str,
        workers: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        recs: List[Dict[str, str]] = []
        seen_sigs = set()
        for w in workers:
            if w.get("status") not in ("completed", "verified"):
                continue
            rec = (w.get("recommendation") or "").strip()
            if rec:
                sig = _normalize_choice_signature(rec)
                recs.append(
                    {
                        "task_id": w["id"],
                        "agent": w["agent"],
                        "recommendation": rec,
                        "sig": sig,
                    }
                )
                seen_sigs.add(sig)

        if len(seen_sigs) > 1:
            cid = _new_id("conf")
            options = [
                {
                    "agent": r["agent"],
                    "task_id": r["task_id"],
                    "recommendation": r["recommendation"],
                }
                for r in recs
            ]
            conflict = self.store.create_conflict(
                conflict_id=cid,
                parent_task_id=parent_task_id,
                project_id=project_id,
                topic=goal[:160],
                options=options,
            )
            self.store.add_log(
                parent_task_id,
                f"Detected conflicting recommendations ({cid}); stopped for Owner decision.",
                level="WARN",
            )
            return conflict

        # Also flag overlapping edits across distinct worktree tasks
        if len(workers) > 1:
            file_owners: Dict[str, List[str]] = {}
            for w in workers:
                wt = w.get("worktree_path") or ""
                if wt and Path(wt).exists():
                    info = self.worktrees.inspect_changes(Path(wt))
                    for f in info.get("changed_files", []):
                        file_owners.setdefault(f, []).append(w["agent"])
            overlaps = {f: owners for f, owners in file_owners.items() if len(owners) > 1}
            if overlaps:
                cid = _new_id("conf")
                options = [
                    {
                        "file": f,
                        "agents": owners,
                        "recommendation": f"Merge conflict risk on {f} ({', '.join(owners)})",
                    }
                    for f, owners in overlaps.items()
                ]
                return self.store.create_conflict(
                    conflict_id=cid,
                    parent_task_id=parent_task_id,
                    project_id=project_id,
                    topic=f"Overlapping file edits for '{goal[:100]}'",
                    options=options,
                )
        return None

    def resolve_conflict(
        self,
        conflict_id: str,
        owner_choice: str,
        decided_by: str = "owner",
        resolution_notes: str = "",
    ) -> Dict[str, Any]:
        if decided_by != "owner":
            raise PermissionError("Only the Owner can resolve conflicting agent recommendations.")
        conf = self.store.get_conflict(conflict_id)
        if not conf:
            raise ValueError(f"Unknown conflict '{conflict_id}'.")
        updated = self.store.resolve_conflict(conflict_id, owner_choice, resolution_notes)
        self.store.update_task(
            conf["parent_task_id"],
            status="completed",
            result_summary=f"Owner resolved conflict '{conflict_id}': {owner_choice}",
            finished_at=time.time(),
        )
        return updated  # type: ignore[return-value]

    def get_task_diff(self, task_id: str) -> Dict[str, Any]:
        task = self.store.get_task(task_id)
        if not task:
            raise ValueError(f"Unknown task '{task_id}'.")
        wt = task.get("worktree_path") or ""
        if not wt:
            return {"task_id": task_id, "worktree": False, "changed_files": [], "diff_stat": "", "diff_excerpt": ""}
        info = self.worktrees.inspect_changes(Path(wt))
        info["task_id"] = task_id
        info["worktree"] = True
        info["branch_name"] = task.get("branch_name", "")
        return info

    def cleanup_task_worktree(self, task_id: str, decided_by: str = "owner") -> Dict[str, Any]:
        if decided_by != "owner":
            raise PermissionError("Only the Owner can remove task worktrees.")
        task = self.store.get_task(task_id)
        if not task:
            raise ValueError(f"Unknown task '{task_id}'.")
        proj = self.store.get_project(task["project_id"])
        if not proj:
            raise ValueError(f"Unknown project '{task['project_id']}'.")
        wt = task.get("worktree_path") or ""
        if not wt:
            return {"task_id": task_id, "removed": False, "message": "Task has no worktree."}
        ok = self.worktrees.remove_worktree(
            Path(proj["path"]), Path(wt), task.get("branch_name", "")
        )
        if ok:
            self.store.update_task(task_id, worktree_path="", branch_name="")
            self.store.add_log(task_id, f"Owner removed worktree {wt}.")
        return {"task_id": task_id, "removed": ok}

    def run_independent_review(
        self,
        task_id: str,
        reviewer_agent: Optional[str] = None,
    ) -> Dict[str, Any]:
        task = self.store.get_task(task_id)
        if not task:
            raise ValueError(f"Unknown task '{task_id}'.")
        proj = self.store.get_project(task["project_id"])
        if not proj:
            raise ValueError(f"Unknown project '{task['project_id']}'.")

        author = task["agent"]
        if reviewer_agent is None or reviewer_agent == "auto":
            reviewer_agent = self._pick_ready_reviewer(author)
        if reviewer_agent not in self.adapters:
            raise ValueError(f"Unsupported reviewer agent '{reviewer_agent}'.")

        base_repo = Path(proj["path"])
        target_path = Path(task["worktree_path"]) if task.get("worktree_path") else base_repo
        has_worktree = bool(task.get("worktree_path"))
        diff_info = (
            self.worktrees.inspect_changes(target_path)
            if has_worktree
            else {"diff_stat": "", "diff_excerpt": "", "agents_md_modified": False, "changed_files": []}
        )
        if has_worktree:
            lint_ok, lint_out = self.toolkit.run_ruff_check(
                target_path, files=diff_info.get("changed_files", [])
            )
            test_ok, test_out = self.toolkit.run_test_command(
                target_path, proj.get("test_command", ""), base_repo_path=base_repo
            )
        else:
            lint_ok, lint_out = True, "Read-only inspection: lint skipped (no files modified)."
            test_ok, test_out = None, "Read-only inspection: test execution skipped."
        agents_md, _ = read_project_instructions(base_repo)
        review_adapter = self.adapters[reviewer_agent]
        compact_argv = bool(getattr(review_adapter, "prefers_compact_argv", False))

        review_prompt = build_governed_prompt(
            task_prompt=(
                f"Perform an independent read-only Ponytail code review & verification check for task {task_id} "
                f"authored by '{author}'.\n"
                f"Author summary:\n{(task.get('result_summary') or '')[:900]}\n\n"
                f"Worktree diff stat:\n{diff_info.get('diff_stat', '(read-only / no diff)')}\n\n"
                f"AGENTS.md untouched check: {not diff_info.get('agents_md_modified', False)}\n"
                f"Ruff lint passed={lint_ok}:\n{lint_out[:600]}\n\n"
                f"Test passed={test_ok}:\n{test_out[:800]}\n\n"
                "Do NOT invoke shell/command execution tools; rely on file-reading tools and the evidence above. "
                "End your response with VERDICT: PASS, VERDICT: WARN, or VERDICT: FAIL."
            ),
            project_name=proj["name"],
            role="independent_reviewer",
            mode="read_only",
            agents_md_text=agents_md,
            compact_for_argv=compact_argv,
        )
        res = review_adapter.execute(
            review_prompt, workdir=target_path, mode="read_only", task_id=f"rev-{task_id}"
        )

        deliverables = self.store.list_deliverables(task_id)
        changed_files = diff_info.get("changed_files", [])
        changed_code = any(
            Path(f).suffix.lower() in (".py", ".js", ".ts", ".jsx", ".tsx", ".c", ".cpp", ".h", ".ino")
            for f in changed_files
        )
        has_evidence = bool((res.stdout or "").strip() or deliverables or changed_files)

        verdict = "PASS" if res.ok and lint_ok and (test_ok in (True, None)) and has_evidence else "WARN"
        upper_out = res.stdout.upper()
        if (
            diff_info.get("agents_md_modified")
            or "VERDICT: FAIL" in upper_out
            or test_ok is False
            or not lint_ok
        ):
            verdict = "FAIL"
        elif has_worktree and changed_code and test_ok is None:
            # Code changes without an automated test pass cannot be marked verified
            verdict = "WARN"
        elif "VERDICT: WARN" in upper_out or not res.ok:
            verdict = "WARN"

        rev_summary = res.summary or res.stderr or "Review finished."
        if has_worktree and changed_code and test_ok is None and verdict == "WARN":
            rev_summary += "\n[Evidence gap]: Code files changed without configured automated test verification."

        rev = self.store.create_review(
            review_id=_new_id("rev"),
            task_id=task_id,
            reviewer_agent=reviewer_agent,
            verdict=verdict,
            summary=rev_summary,
            test_passed=test_ok,
            test_output=test_out,
            lint_passed=lint_ok,
            lint_output=lint_out,
        )
        if verdict == "PASS":
            self.store.update_task(task_id, status="verified", verification_status="verified")
        elif verdict == "FAIL" and task.get("status") in ("completed", "needs_verification"):
            self.store.update_task(
                task_id,
                status="failed",
                verification_status="failed",
                error=f"Independent review verdict FAIL by {reviewer_agent}.",
            )
        elif verdict == "WARN" and task.get("status") in ("completed", "needs_verification"):
            self.store.update_task(
                task_id,
                status="needs_verification",
                verification_status="needs_verification",
            )
        self.store.add_log(task_id, f"Independent review by {reviewer_agent}: verdict={verdict}")
        return rev

    def cancel_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        task = self.store.get_task(task_id)
        if not task:
            return None
        with self._futures_lock:
            fut = self._futures.get(task_id)
            if fut and not fut.done():
                fut.cancel()
        if task["agent"] in self.adapters:
            self.adapters[task["agent"]].cancel(task_id)
        self.store.add_log(task_id, "Task cancelled by request.", level="WARN")
        updated = self.store.update_task(task_id, status="cancelled", finished_at=time.time())
        if updated and updated.get("parent_task_id"):
            self._refresh_parent_if_all_settled(updated["parent_task_id"])
        return updated

    def shutdown(self) -> None:
        for adapter in self.adapters.values():
            adapter.cancel_all()
        self._pool.shutdown(wait=False, cancel_futures=True)
        for th in self._watcher_threads:
            if th.is_alive():
                th.join(timeout=1.0)
        self.store.close()
