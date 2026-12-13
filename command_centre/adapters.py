from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import threading
from typing import Callable, Dict, List, Optional


def _prefer_cmd_on_windows(exe_path: str) -> str:
    p = Path(exe_path)
    if p.suffix.lower() == ".ps1":
        cmd_alt = p.with_suffix(".cmd")
        if cmd_alt.exists():
            return str(cmd_alt)
    return exe_path


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """Terminate a process and any Windows child processes cleanly."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
            )
            return
        except Exception:
            pass
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


@dataclass(frozen=True)
class AdapterResult:
    agent: str
    ok: bool
    exit_code: int
    stdout: str
    stderr: str
    summary: str
    recommendation: str = ""
    auth_required: bool = False
    cancelled: bool = False
    command_preview: str = ""


def _extract_recommendation(text: str) -> str:
    for line in (text or "").splitlines():
        m = re.search(r"\bRECOMMENDATION:\s*(.+)$", line, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return ""


def _summarize_output(stdout: str, stderr: str, max_len: int = 2400) -> str:
    body = (stdout or "").strip() or (stderr or "").strip()
    if len(body) <= max_len:
        return body
    return body[:max_len] + "\n...[truncated]"


class BaseAgentAdapter:
    name: str = "base"

    def __init__(
        self,
        executable: str,
        timeout_sec: int = 300,
        runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
    ):
        self.executable = _prefer_cmd_on_windows(executable)
        self.timeout_sec = timeout_sec
        self._run = runner
        self._proc_lock = threading.RLock()
        self._active_procs: Dict[str, subprocess.Popen] = {}
        self._cancelled_ids: set[str] = set()

    def build_command(self, prompt: str, workdir: Path, mode: str) -> tuple[List[str], Optional[str]]:
        raise NotImplementedError

    def _run_short(self, cmd: List[str], timeout: int = 15) -> subprocess.CompletedProcess:
        fn = self._run if self._run is not None else subprocess.run
        return fn(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    def check_auth(self) -> tuple[bool, str]:
        """Override in subclasses to verify real authentication status safely."""
        return True, "Configured"

    def probe(self) -> Dict[str, str]:
        try:
            proc = self._run_short([self.executable, "--version"], timeout=15)
            out = (proc.stdout or proc.stderr).strip().splitlines()
            if proc.returncode != 0:
                return {
                    "agent": self.name,
                    "executable": self.executable,
                    "available": "false",
                    "authenticated": "false",
                    "auth_status": out[0] if out else "CLI error",
                    "version": "unavailable",
                }
            auth_ok, auth_msg = self.check_auth()
            return {
                "agent": self.name,
                "executable": self.executable,
                "available": "true" if auth_ok else "false",
                "installed": "true",
                "authenticated": "true" if auth_ok else "false",
                "auth_status": auth_msg,
                "version": out[0] if out else "unknown",
            }
        except Exception as exc:
            return {
                "agent": self.name,
                "executable": self.executable,
                "available": "false",
                "installed": "false",
                "authenticated": "false",
                "auth_status": str(exc),
                "version": "missing",
            }

    def cancel(self, task_id: str) -> bool:
        with self._proc_lock:
            self._cancelled_ids.add(task_id)
            proc = self._active_procs.get(task_id)
        if proc is not None:
            _kill_process_tree(proc)
            return True
        return False

    def cancel_all(self) -> int:
        with self._proc_lock:
            items = list(self._active_procs.items())
            for tid, _ in items:
                self._cancelled_ids.add(tid)
        for _, proc in items:
            _kill_process_tree(proc)
        return len(items)

    def execute(
        self,
        prompt: str,
        workdir: Path,
        mode: str = "read_only",
        task_id: str = "",
    ) -> AdapterResult:
        cmd, stdin_text = self.build_command(prompt, Path(workdir), mode)
        preview = " ".join(cmd[:6]) + (" ..." if len(cmd) > 6 else "")

        if self._run is not None:
            # Injected deterministic runner path (unit tests)
            try:
                proc = self._run(
                    cmd,
                    input=stdin_text,
                    cwd=str(workdir),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_sec,
                )
                return self._build_result(
                    proc.returncode, proc.stdout or "", proc.stderr or "", preview
                )
            except subprocess.TimeoutExpired:
                return AdapterResult(
                    agent=self.name,
                    ok=False,
                    exit_code=-1,
                    stdout="",
                    stderr=f"{self.name} execution timed out after {self.timeout_sec}s.",
                    summary=f"Timed out after {self.timeout_sec}s.",
                    command_preview=preview,
                )
            except FileNotFoundError:
                return AdapterResult(
                    agent=self.name,
                    ok=False,
                    exit_code=-1,
                    stdout="",
                    stderr=f"Executable not found: {self.executable}",
                    summary=f"Executable not found: {self.executable}",
                    command_preview=preview,
                )

        # Live Popen execution with cancellation + Windows process-tree timeout cleanup
        try:
            popen = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(workdir),
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError:
            return AdapterResult(
                agent=self.name,
                ok=False,
                exit_code=-1,
                stdout="",
                stderr=f"Executable not found: {self.executable}",
                summary=f"Executable not found: {self.executable}",
                command_preview=preview,
            )

        track_id = task_id or f"_anon_{popen.pid}"
        with self._proc_lock:
            if track_id in self._cancelled_ids:
                self._cancelled_ids.discard(track_id)
                _kill_process_tree(popen)
                return AdapterResult(
                    agent=self.name,
                    ok=False,
                    exit_code=-1,
                    stdout="",
                    stderr="Cancelled before execution.",
                    summary="Cancelled by request.",
                    cancelled=True,
                    command_preview=preview,
                )
            self._active_procs[track_id] = popen

        try:
            stdout, stderr = popen.communicate(input=stdin_text, timeout=self.timeout_sec)
        except subprocess.TimeoutExpired:
            _kill_process_tree(popen)
            try:
                out_rest, err_rest = popen.communicate(timeout=2)
            except Exception:
                out_rest, err_rest = "", ""
            return AdapterResult(
                agent=self.name,
                ok=False,
                exit_code=-1,
                stdout=out_rest or "",
                stderr=f"{self.name} execution timed out after {self.timeout_sec}s. {err_rest}".strip(),
                summary=f"Timed out after {self.timeout_sec}s.",
                command_preview=preview,
            )
        finally:
            with self._proc_lock:
                self._active_procs.pop(track_id, None)
                was_cancelled = track_id in self._cancelled_ids
                self._cancelled_ids.discard(track_id)

        if was_cancelled:
            return AdapterResult(
                agent=self.name,
                ok=False,
                exit_code=popen.returncode if popen.returncode is not None else -1,
                stdout=stdout or "",
                stderr="Task cancelled by request.",
                summary="Task cancelled by request.",
                cancelled=True,
                command_preview=preview,
            )

        return self._build_result(
            popen.returncode if popen.returncode is not None else -1,
            stdout or "",
            stderr or "",
            preview,
        )

    def _build_result(
        self, exit_code: int, stdout: str, stderr: str, preview: str
    ) -> AdapterResult:
        combined = f"{stdout}\n{stderr}"
        auth_needed = any(
            marker in combined
            for marker in (
                "Not logged in",
                "Please run /login",
                "Please set an Auth method",
                "agy login",
            )
        )
        headless_denied = (
            "no output produced" in combined.lower()
            and "auto-denied" in combined.lower()
        )
        ok = exit_code == 0 and not auth_needed and not headless_denied
        return AdapterResult(
            agent=self.name,
            ok=ok,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            summary=_summarize_output(stdout, stderr),
            recommendation=_extract_recommendation(stdout),
            auth_required=auth_needed,
            command_preview=preview,
        )


class CodexAdapter(BaseAgentAdapter):
    name = "codex"

    def check_auth(self) -> tuple[bool, str]:
        try:
            proc = self._run_short([self.executable, "login", "status"], timeout=10)
            txt = (proc.stdout or proc.stderr).strip()
            if proc.returncode == 0 and "logged in" in txt.lower():
                return True, txt.splitlines()[0]
            return False, txt or "Not logged in (run codex login)"
        except Exception as exc:
            return False, str(exc)

    def build_command(self, prompt: str, workdir: Path, mode: str) -> tuple[List[str], Optional[str]]:
        sandbox = "read-only" if mode == "read_only" else "workspace-write"
        cmd = [
            self.executable,
            "exec",
            "-c",
            'approval_policy="never"',
            "--sandbox",
            sandbox,
            "--ephemeral",
        ]
        if not (Path(workdir) / ".git").exists():
            cmd.append("--skip-git-repo-check")
        cmd.extend(["-C", str(workdir), "-"])
        return cmd, prompt


class ClaudeAdapter(BaseAgentAdapter):
    name = "claude"

    def check_auth(self) -> tuple[bool, str]:
        try:
            proc = self._run_short([self.executable, "auth", "status"], timeout=10)
            raw = (proc.stdout or proc.stderr).strip()
            try:
                data = json.loads(raw)
                if bool(data.get("loggedIn")):
                    return True, f"Logged in ({data.get('authMethod', 'authenticated')})"
                return False, "Not logged in (run `claude` then `/login`)"
            except json.JSONDecodeError:
                if proc.returncode == 0:
                    return True, "Authenticated"
                return False, "Not logged in (run `claude` then `/login`)"
        except Exception as exc:
            return False, str(exc)

    def build_command(self, prompt: str, workdir: Path, mode: str) -> tuple[List[str], Optional[str]]:
        if mode == "read_only":
            perm = "plan"
            tools = "Read,Glob,Grep"
        else:
            perm = "acceptEdits"
            tools = "Read,Glob,Grep,Edit,Write,Bash"
        cmd = [
            self.executable,
            "-p",
            "--permission-mode",
            perm,
            "--tools",
            tools,
        ]
        return cmd, prompt


class AntigravityAdapter(BaseAgentAdapter):
    name = "antigravity"
    prefers_compact_argv: bool = True

    def check_auth(self) -> tuple[bool, str]:
        try:
            proc = self._run_short([self.executable, "login", "--status"], timeout=10)
            txt = (proc.stdout or proc.stderr).strip()
            if proc.returncode == 0:
                if "oauth" in txt.lower():
                    return True, "Authenticated (Google OAuth personal account)"
                return True, "Authenticated"
            return False, "Not signed in (run `agy login`)"
        except Exception as exc:
            return False, str(exc)

    def build_command(self, prompt: str, workdir: Path, mode: str) -> tuple[List[str], Optional[str]]:
        agy_mode = "plan" if mode == "read_only" else "accept-edits"
        single_line_prompt = " ".join(prompt.replace("\r", " ").splitlines()).strip()
        if len(single_line_prompt) > 6500:
            single_line_prompt = single_line_prompt[:6450] + " ...[prompt compacted for CLI arg limit]"
        cmd = [
            self.executable,
            "--mode",
            agy_mode,
            "--settings",
            '{"permissions":{"deny":["command"]}}',
            f"--print={single_line_prompt}",
        ]
        return cmd, None


class ToolkitIntegrations:
    """Wraps Repomix, Beads (bd), Ruff, and project test runners safely."""

    def __init__(
        self,
        tool_paths: Dict[str, str],
        runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
    ):
        self.tools = {k: _prefer_cmd_on_windows(v) for k, v in tool_paths.items()}
        self._run = runner if runner is not None else subprocess.run

    def pack_with_repomix(self, project_path: Path, output_file: Path) -> Dict[str, str]:
        repomix = self.tools["repomix"]
        output_file.parent.mkdir(parents=True, exist_ok=True)
        proc = self._run(
            [
                repomix,
                str(project_path),
                "--style",
                "markdown",
                "--output",
                str(output_file),
                "--no-git-sort-by-changes",
            ],
            cwd=str(output_file.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        return {
            "ok": "true" if proc.returncode == 0 and output_file.exists() else "false",
            "output_file": str(output_file),
            "stdout": _summarize_output(proc.stdout or "", proc.stderr or "", max_len=1200),
        }

    def read_beads_ready(self, project_path: Path) -> Dict[str, str]:
        if not (Path(project_path) / ".beads").exists():
            return {"enabled": "false", "output": "No .beads tracker initialized in project."}
        bd = self.tools["bd"]
        proc = self._run(
            [bd, "ready", "--json"],
            cwd=str(project_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        return {
            "enabled": "true",
            "ok": "true" if proc.returncode == 0 else "false",
            "output": _summarize_output(proc.stdout or "", proc.stderr or "", max_len=2000),
        }

    def run_ruff_check(
        self, target_path: Path, files: Optional[List[str]] = None
    ) -> tuple[bool, str]:
        ruff = self.tools["ruff"]
        if files is not None:
            py_targets = [
                f
                for f in files
                if f.lower().endswith(".py") and (Path(target_path) / f).is_file()
            ]
            if not py_targets:
                return True, "No modified Python files to lint."
            targets = py_targets
        else:
            targets = ["."]
        proc = self._run(
            [ruff, "check", "--select", "E4,E7,E9,F", *targets],
            cwd=str(target_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        return proc.returncode == 0, _summarize_output(proc.stdout or "", proc.stderr or "", 2000)

    def run_test_command(
        self,
        target_path: Path,
        test_command: str,
        base_repo_path: Optional[Path] = None,
    ) -> tuple[Optional[bool], str]:
        clean = (test_command or "").strip()
        if not clean:
            return None, "No test_command configured for project."
        parts = [p.strip('"').strip("'") for p in shlex.split(clean, posix=False)]
        if not parts:
            return None, "No test_command configured for project."

        # If test_command references a relative venv interpreter in a worktree where venv isn't copied,
        # resolve the interpreter path against base_repo_path cleanly.
        exe_cand = Path(parts[0])
        if not exe_cand.is_absolute():
            wt_rel = (Path(target_path) / exe_cand)
            if not wt_rel.exists() and base_repo_path is not None:
                base_rel = (Path(base_repo_path) / exe_cand).resolve()
                if base_rel.exists():
                    parts[0] = str(base_rel)

        try:
            proc = self._run(
                parts,
                cwd=str(target_path),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            return proc.returncode == 0, _summarize_output(proc.stdout or "", proc.stderr or "", 2500)
        except Exception as exc:
            return False, f"Failed running test command: {exc}"
