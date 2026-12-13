from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import subprocess
from typing import Callable, List, Optional


@dataclass(frozen=True)
class WorktreeInfo:
    task_id: str
    repo_path: Path
    worktree_path: Path
    branch_name: str


def read_project_instructions(project_path: Path) -> tuple[str, str]:
    """Read AGENTS.md from a project root cleanly and return (content, sha256_prefix)."""
    root = Path(project_path)
    agents_file = root / "AGENTS.md"
    if not agents_file.exists():
        return "", ""
    content = agents_file.read_text(encoding="utf-8", errors="replace")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    return content, digest


def build_governed_prompt(
    task_prompt: str,
    project_name: str,
    role: str,
    mode: str,
    agents_md_text: str,
    extra_context: str = "",
    compact_for_argv: bool = False,
) -> str:
    """
    Build a structured subordinate-agent prompt that enforces Command Structure and
    locked project AGENTS.md rules without allowing agents to override them.
    """
    if mode == "read_only":
        mode_rule = "STRICT READ-ONLY MODE: Do NOT modify, create, delete, commit, or push any files. Do NOT execute hardware, write, or destructive commands."
    elif mode == "deliverable_dir":
        mode_rule = "DELIVERABLES OUTPUT MODE: Read project files read-only; write generated reports or artifacts ONLY inside the deliverables directory provided. Do NOT modify source files or AGENTS.md."
    else:
        mode_rule = "ISOLATED WORKTREE MODE: Work strictly inside your assigned directory. Follow Ponytail minimalism and Superpowers TDD/verification. Do NOT modify AGENTS.md, push, add remotes, or install dependencies without approval."

    sections = [
        "=== COMMAND STRUCTURE & AUTHORIZATION ===",
        f"Project: {project_name} | Role: {role} | Mode: {mode} ({mode_rule})",
        "Command Hierarchy: Owner -> Emperor/Commander (ChatGPT) -> Command Centre -> Subordinate Agent (You).",
        "Subordinate Authority: You MUST strictly obey project AGENTS.md constraints and NEVER override safety rules.",
        "",
    ]

    if compact_for_argv:
        # Keep CLI argument well below Windows CreateProcess limits while enforcing AGENTS.md
        if agents_md_text:
            sections.append(
                "=== LOCKED PROJECT INSTRUCTIONS ===\nRead and strictly enforce AGENTS.md in the working directory."
            )
            sections.append("")
    else:
        trimmed_rules = (agents_md_text or "").strip()
        if len(trimmed_rules) > 6000:
            trimmed_rules = (
                trimmed_rules[:6000]
                + "\n...[truncated AGENTS.md; read AGENTS.md directly for full details]"
            )
        if trimmed_rules:
            sections.extend(
                [
                    "=== LOCKED PROJECT INSTRUCTIONS (AGENTS.md) ===",
                    trimmed_rules,
                    "",
                ]
            )

    if extra_context:
        ctx = extra_context.strip()
        if compact_for_argv and len(ctx) > 2000:
            ctx = ctx[:2000] + "\n...[truncated]"
        sections.extend(["=== SUPPLEMENTAL CONTEXT ===", ctx, ""])

    sections.extend(
        [
            "=== TASK OBJECTIVE ===",
            task_prompt.strip(),
            "",
            "=== OUTPUT FORMAT ===",
            "Keep your final answer concise and evidence-backed (file paths/symbols). "
            "If you propose a specific architectural or implementation choice, include one line: "
            "'RECOMMENDATION: <short choice summary>'. Report skipped/unverified checks honestly.",
        ]
    )
    return "\n".join(sections)


class GitWorktreeManager:
    """Creates, inspects, and cleans up isolated Git worktrees outside target repositories."""

    def __init__(
        self,
        worktrees_root: Path,
        git_exe: str = "git",
        runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
    ):
        self.worktrees_root = Path(worktrees_root)
        self.worktrees_root.mkdir(parents=True, exist_ok=True)
        self.git_exe = git_exe
        self._run = runner if runner is not None else subprocess.run

    def _git(self, repo_path: Path, *args: str) -> subprocess.CompletedProcess:
        return self._run(
            [self.git_exe, "-C", str(repo_path), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )

    def is_git_repo(self, project_path: Path) -> bool:
        proc = self._git(project_path, "rev-parse", "--is-inside-work-tree")
        return proc.returncode == 0 and proc.stdout.strip().lower() == "true"

    def create_worktree(self, repo_path: Path, task_id: str, agent_name: str) -> WorktreeInfo:
        repo = Path(repo_path).resolve()
        if not self.is_git_repo(repo):
            raise RuntimeError(f"Target project is not a Git repository: {repo}")

        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "-", f"{task_id}-{agent_name}")[:64]
        branch_name = f"cc/{safe_id}"
        wt_path = (self.worktrees_root / safe_id).resolve()

        proc = self._git(repo, "worktree", "add", "-b", branch_name, str(wt_path), "HEAD")
        if proc.returncode != 0:
            raise RuntimeError(
                f"Failed to create Git worktree at {wt_path}: {proc.stderr.strip() or proc.stdout.strip()}"
            )
        return WorktreeInfo(
            task_id=task_id,
            repo_path=repo,
            worktree_path=wt_path,
            branch_name=branch_name,
        )

    def inspect_changes(self, worktree_path: Path) -> dict:
        wt = Path(worktree_path)
        if not wt.exists():
            return {
                "exists": False,
                "changed_files": [],
                "untracked_files": [],
                "agents_md_modified": False,
                "diff_stat": "",
                "diff_excerpt": "",
            }

        status_proc = self._git(wt, "status", "--porcelain")
        changed_files: List[str] = []
        untracked_files: List[str] = []
        for line in status_proc.stdout.splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            rel = line[3:].strip().strip('"')
            changed_files.append(rel)
            if code == "??":
                untracked_files.append(rel)

        agents_md_modified = any(
            Path(f).name.upper() == "AGENTS.MD" for f in changed_files
        )

        stat_proc = self._git(wt, "diff", "--stat", "HEAD")
        diff_proc = self._git(wt, "diff", "HEAD")

        untracked_notes: List[str] = []
        for rel in untracked_files[:10]:
            fp = (wt / rel).resolve()
            if fp.is_file() and (wt.resolve() in fp.parents):
                try:
                    preview = fp.read_text(encoding="utf-8", errors="replace")[:1200]
                except OSError:
                    preview = "<unreadable>"
                untracked_notes.append(f"--- NEW FILE: {rel} ---\n{preview}")

        stat_text = stat_proc.stdout.strip()
        if untracked_files:
            extra_stat = f"New untracked file(s): {', '.join(untracked_files)}"
            stat_text = f"{stat_text}\n{extra_stat}".strip() if stat_text else extra_stat

        diff_text = diff_proc.stdout[:10000]
        if untracked_notes:
            diff_text = (diff_text + "\n" + "\n".join(untracked_notes)).strip()[:12000]

        return {
            "exists": True,
            "changed_files": changed_files,
            "untracked_files": untracked_files,
            "agents_md_modified": agents_md_modified,
            "diff_stat": stat_text,
            "diff_excerpt": diff_text,
        }

    def remove_worktree(self, repo_path: Path, worktree_path: Path, branch_name: str = "") -> bool:
        repo = Path(repo_path)
        wt = Path(worktree_path)
        res = self._git(repo, "worktree", "remove", "--force", str(wt))
        self._git(repo, "worktree", "prune")
        if branch_name:
            self._git(repo, "branch", "-D", branch_name)
        return res.returncode == 0
