import csv
from dataclasses import dataclass
import hashlib
import html as html_lib
import json
from pathlib import Path
import re
import statistics
from typing import Any, Dict, List, Optional
import urllib.error
import urllib.request

from command_centre.adapters import AdapterResult, BaseAgentAdapter

_IGNORED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".ruff_cache",
    ".pytest_cache",
    "certs",
    "data",
    "worktrees",
    "logs",
    "deliverables",
}

_BLOCKED_FILE_RE = re.compile(
    r"(?:^\.env(?:\.|$)|\.pem$|\.key$|\.pfx$|auth_token\.txt$|secret|credential)",
    re.IGNORECASE,
)


def _is_safe_workspace_file(root: Path, fp: Path) -> bool:
    try:
        rel = fp.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    if any(part in _IGNORED_DIRS or part.startswith(".env") for part in rel.parts):
        return False
    if _BLOCKED_FILE_RE.search(fp.name):
        return False
    return fp.is_file()


def _extract_deliverables_dir_from_prompt(prompt: str) -> Optional[Path]:
    m = re.search(r"Deliverables output folder[^:]*:\s*(.+)$", prompt, re.MULTILINE)
    if not m:
        return None
    cand = Path(m.group(1).strip())
    return cand if cand.exists() and cand.is_dir() else None


@dataclass(frozen=True)
class CapabilitySpec:
    id: str
    display_name: str
    kind: str  # "local_engine" | "cli_agent" | "local_llm"
    capabilities: tuple[str, ...]
    access_tier: str  # "free_local" | "oauth_account"
    modes: tuple[str, ...]
    description: str


CAPABILITY_SPECS: Dict[str, CapabilitySpec] = {
    "local_files": CapabilitySpec(
        id="local_files",
        display_name="Local Files & Docs",
        kind="local_engine",
        capabilities=("doc_process", "knowledge_search", "read_only"),
        access_tier="free_local",
        modes=("read_only", "deliverable_dir"),
        description="Built-in offline file inventory, document extractor, and Markdown summary builder.",
    ),
    "local_data": CapabilitySpec(
        id="local_data",
        display_name="Local Data Analyzer",
        kind="local_engine",
        capabilities=("data_analysis", "chart_generation"),
        access_tier="free_local",
        modes=("read_only", "deliverable_dir"),
        description="Built-in offline CSV/TSV/JSON profiler producing Markdown stats, JSON metrics, and SVG charts.",
    ),
    "local_ollama": CapabilitySpec(
        id="local_ollama",
        display_name="Ollama Local LLM",
        kind="local_llm",
        capabilities=("planning", "doc_process", "research_synthesis"),
        access_tier="free_local",
        modes=("read_only", "deliverable_dir"),
        description="Optional offline LLM via http://127.0.0.1:11434 when local Ollama is running.",
    ),
    "codex": CapabilitySpec(
        id="codex",
        display_name="OpenAI Codex CLI",
        kind="cli_agent",
        capabilities=("code_edit", "code_review", "planning", "research_synthesis"),
        access_tier="oauth_account",
        modes=("read_only", "deliverable_dir", "worktree_write"),
        description="OpenAI Codex coding and audit agent (ChatGPT account or API auth).",
    ),
    "antigravity": CapabilitySpec(
        id="antigravity",
        display_name="Google Antigravity CLI",
        kind="cli_agent",
        capabilities=("code_edit", "code_review", "ui_design", "research_synthesis"),
        access_tier="oauth_account",
        modes=("read_only", "deliverable_dir", "worktree_write"),
        description="Google Antigravity UI/code agent and independent reviewer (Google OAuth).",
    ),
    "claude": CapabilitySpec(
        id="claude",
        display_name="Anthropic Claude Code CLI",
        kind="cli_agent",
        capabilities=("code_edit", "code_review", "research_synthesis"),
        access_tier="oauth_account",
        modes=("read_only", "deliverable_dir", "worktree_write"),
        description="Anthropic Claude Code agent (requires interactive /login auth).",
    ),
}


class LocalFileProcessorAdapter(BaseAgentAdapter):
    """Built-in offline document/file inspector & Markdown summary builder."""

    name = "local_files"

    def __init__(self, timeout_sec: int = 60):
        super().__init__("builtin:local_files", timeout_sec=timeout_sec)

    def probe(self) -> Dict[str, str]:
        return {
            "agent": self.name,
            "executable": "python-stdlib",
            "available": "true",
            "installed": "true",
            "authenticated": "true",
            "auth_status": "Built-in offline tool (no account needed)",
            "version": "1.0",
        }

    def execute(
        self,
        prompt: str,
        workdir: Path,
        mode: str,
        task_id: Optional[str] = None,
    ) -> AdapterResult:
        root = Path(workdir).resolve()
        if not root.exists():
            return AdapterResult(self.name, False, 1, "", "Workspace folder not found.", "Workspace missing.")

        scanned: List[Dict[str, Any]] = []
        snippets: List[str] = []
        text_exts = {".md", ".txt", ".py", ".json", ".csv", ".yaml", ".yml", ".toml", ".log", ".html"}
        tokens = set(re.findall(r"[a-zA-Z0-9_.-]{3,}", prompt.lower()))

        for fp in sorted(root.rglob("*")):
            if len(scanned) >= 200:
                break
            if not _is_safe_workspace_file(root, fp):
                continue
            rel = fp.relative_to(root).as_posix()
            size = fp.stat().st_size
            scanned.append({"path": rel, "size": size, "ext": fp.suffix.lower()})

            if fp.suffix.lower() in text_exts and size <= 512_000 and len(snippets) < 12:
                rel_lower = rel.lower()
                is_priority = any(t in rel_lower for t in tokens) or fp.name.lower() in ("readme.md", "agents.md")
                if is_priority or len(snippets) < 5:
                    txt = fp.read_text(encoding="utf-8", errors="replace")
                    headings = [ln.strip() for ln in txt.splitlines() if ln.lstrip().startswith("#")][:6]
                    preview = "\n".join(txt.splitlines()[:18]).strip()
                    snippets.append(
                        f"### `{rel}` ({size} bytes)\n"
                        + (f"Headings: {', '.join(headings)}\n" if headings else "")
                        + f"```text\n{preview[:900]}\n```"
                    )

        total_bytes = sum(f["size"] for f in scanned)
        report = (
            f"# Local File & Document Report\n\n"
            f"- **Workspace:** `{root.name}`\n"
            f"- **Safe files scanned:** {len(scanned)} ({total_bytes:,} bytes total; secrets/ignored folders excluded)\n\n"
            "## Inventory (Top Files)\n"
            + "\n".join(f"- `{f['path']}` ({f['size']} B)" for f in scanned[:25])
            + ("\n\n## Content Excerpts\n\n" + "\n\n".join(snippets) if snippets else "")
            + "\n\nRECOMMENDATION: Review extracted summaries and choose follow-up edits if needed.\n"
        )

        del_dir = _extract_deliverables_dir_from_prompt(prompt)
        if mode == "deliverable_dir" and del_dir is not None:
            (del_dir / "files_summary.md").write_text(report, encoding="utf-8")

        return AdapterResult(
            agent=self.name,
            ok=True,
            exit_code=0,
            stdout=report,
            stderr="",
            summary=report[:2400],
            recommendation="Review extracted summaries and choose follow-up edits if needed.",
            command_preview="builtin:local_files --read-only-scan",
        )


class LocalDataAnalysisAdapter(BaseAgentAdapter):
    """Built-in offline CSV/TSV/JSON profiler generating stats reports and SVG bar charts."""

    name = "local_data"

    def __init__(self, timeout_sec: int = 60):
        super().__init__("builtin:local_data", timeout_sec=timeout_sec)

    def probe(self) -> Dict[str, str]:
        return {
            "agent": self.name,
            "executable": "python-stdlib",
            "available": "true",
            "installed": "true",
            "authenticated": "true",
            "auth_status": "Built-in offline analyzer (no account needed)",
            "version": "1.0",
        }

    def execute(
        self,
        prompt: str,
        workdir: Path,
        mode: str,
        task_id: Optional[str] = None,
    ) -> AdapterResult:
        root = Path(workdir).resolve()
        if not root.exists():
            return AdapterResult(self.name, False, 1, "", "Workspace folder not found.", "Workspace missing.")

        data_files: List[Path] = []
        for fp in sorted(root.rglob("*")):
            if len(data_files) >= 20:
                break
            if not _is_safe_workspace_file(root, fp):
                continue
            if fp.suffix.lower() in (".csv", ".tsv", ".json") and fp.stat().st_size <= 5_000_000:
                data_files.append(fp)

        if not data_files:
            msg = "No CSV, TSV, or JSON data files found inside safe workspace folders."
            return AdapterResult(
                self.name,
                True,
                0,
                msg,
                "",
                msg,
                command_preview="builtin:local_data",
            )

        metrics_out: List[Dict[str, Any]] = []
        sections: List[str] = ["# Local Data Analysis Report\n"]
        chart_bars: List[tuple[str, float]] = []

        for fp in data_files[:8]:
            rel = fp.relative_to(root).as_posix()
            ext = fp.suffix.lower()
            rows: List[Dict[str, Any]] = []
            if ext in (".csv", ".tsv"):
                delim = "\t" if ext == ".tsv" else ","
                with fp.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                    reader = csv.DictReader(fh, delimiter=delim)
                    for idx, row in enumerate(reader):
                        if idx >= 10000:
                            break
                        rows.append(row)
            elif ext == ".json":
                try:
                    loaded = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(loaded, list):
                        rows = [r for r in loaded[:10000] if isinstance(r, dict)]
                    elif isinstance(loaded, dict):
                        rows = [loaded]
                except Exception:
                    rows = []

            cols: Dict[str, List[float]] = {}
            missing_counts: Dict[str, int] = {}
            all_keys = sorted({k for r in rows for k in r.keys() if k})
            for k in all_keys:
                missing_counts[k] = 0
                cols[k] = []
                for r in rows:
                    val = r.get(k)
                    if val is None or str(val).strip() == "":
                        missing_counts[k] += 1
                        continue
                    try:
                        cols[k].append(float(str(val).replace(",", "")))
                    except ValueError:
                        pass

            col_stats: Dict[str, Any] = {}
            lines = [f"## `{rel}` ({len(rows)} rows, {len(all_keys)} columns)"]
            for k in all_keys:
                nums = cols[k]
                if nums:
                    st = {
                        "count": len(nums),
                        "missing": missing_counts[k],
                        "min": round(min(nums), 4),
                        "max": round(max(nums), 4),
                        "mean": round(statistics.mean(nums), 4),
                        "median": round(statistics.median(nums), 4),
                    }
                    col_stats[k] = st
                    lines.append(
                        f"- **{k}** (numeric, n={st['count']}, missing={st['missing']}): "
                        f"min={st['min']}, mean={st['mean']}, median={st['median']}, max={st['max']}"
                    )
                    if len(chart_bars) < 8:
                        chart_bars.append((f"{fp.stem}:{k}", st["mean"]))
                else:
                    col_stats[k] = {"non_numeric": True, "missing": missing_counts[k]}
                    lines.append(f"- **{k}** (categorical/text, missing={missing_counts[k]})")

            metrics_out.append({"file": rel, "rows": len(rows), "columns": col_stats})
            sections.append("\n".join(lines))

        report_md = "\n\n".join(sections) + "\n\nRECOMMENDATION: Metrics profiled locally without modifying source data.\n"
        del_dir = _extract_deliverables_dir_from_prompt(prompt)
        if mode == "deliverable_dir" and del_dir is not None:
            (del_dir / "analysis_report.md").write_text(report_md, encoding="utf-8")
            (del_dir / "metrics.json").write_text(json.dumps(metrics_out, indent=2), encoding="utf-8")
            if chart_bars:
                (del_dir / "summary_chart.svg").write_text(_render_svg_bar_chart(chart_bars), encoding="utf-8")

        return AdapterResult(
            agent=self.name,
            ok=True,
            exit_code=0,
            stdout=report_md,
            stderr="",
            summary=report_md[:2400],
            recommendation="Metrics profiled locally without modifying source data.",
            command_preview="builtin:local_data --profile-read-only",
        )


def _render_svg_bar_chart(bars: List[tuple[str, float]]) -> str:
    max_val = max((abs(v) for _, v in bars), default=1.0) or 1.0
    width = 640
    row_h = 34
    height = 50 + len(bars) * row_h
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect width="{width}" height="{height}" fill="#080808"/>',
        '<text x="20" y="28" fill="#F2F2F2" font-family="system-ui, sans-serif" font-size="14" font-weight="600">Mean Values Overview</text>',
    ]
    for idx, (label, val) in enumerate(bars):
        y = 48 + idx * row_h
        bar_w = max(4, int((abs(val) / max_val) * 320))
        safe_lbl = html_lib.escape(label[:28])
        parts.append(f'<text x="20" y="{y + 16}" fill="#999999" font-family="monospace" font-size="11">{safe_lbl}</text>')
        parts.append(f'<rect x="230" y="{y + 4}" width="{bar_w}" height="14" rx="3" fill="#3B82F6"/>')
        parts.append(f'<text x="{238 + bar_w}" y="{y + 16}" fill="#F2F2F2" font-family="monospace" font-size="11">{val}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


class LocalOllamaAdapter(BaseAgentAdapter):
    """Optional offline Ollama adapter on loopback 127.0.0.1:11434."""

    name = "local_ollama"

    def __init__(
        self,
        executable: str = "ollama",
        endpoint: str = "http://127.0.0.1:11434",
        timeout_sec: int = 120,
    ):
        super().__init__(executable, timeout_sec=timeout_sec)
        self.endpoint = endpoint.rstrip("/")

    def _fetch_models(self) -> List[str]:
        req = urllib.request.Request(f"{self.endpoint}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=0.35) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]

    def probe(self) -> Dict[str, str]:
        try:
            models = self._fetch_models()
            if not models:
                return {
                    "agent": self.name,
                    "executable": self.executable,
                    "available": "false",
                    "installed": "true",
                    "authenticated": "true",
                    "auth_status": "Ollama running, no local models installed",
                    "version": "127.0.0.1:11434",
                }
            return {
                "agent": self.name,
                "executable": self.executable,
                "available": "true",
                "installed": "true",
                "authenticated": "true",
                "auth_status": f"Local model ready ({models[0]})",
                "version": models[0],
            }
        except Exception:
            return {
                "agent": self.name,
                "executable": self.executable,
                "available": "false",
                "installed": "true" if Path(self.executable).exists() else "false",
                "authenticated": "false",
                "auth_status": "Ollama server offline (optional local LLM)",
                "version": "offline",
            }

    def execute(
        self,
        prompt: str,
        workdir: Path,
        mode: str,
        task_id: Optional[str] = None,
    ) -> AdapterResult:
        try:
            models = self._fetch_models()
        except Exception as exc:
            return AdapterResult(
                self.name,
                False,
                1,
                "",
                f"Local Ollama unavailable: {exc}",
                "Local Ollama server is not running.",
            )
        if not models:
            return AdapterResult(self.name, False, 1, "", "No Ollama models installed.", "No Ollama models found.")

        model = next((m for m in models if "qwen3" in m.lower()), models[0])
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "think": False,
        }
        try:
            req = urllib.request.Request(
                f"{self.endpoint}/api/chat",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = ((data.get("message") or {}).get("content") or "").strip()
            return AdapterResult(
                self.name,
                True,
                0,
                text,
                "",
                text[:2400],
                command_preview=f"ollama:{model}",
            )
        except Exception as exc:
            return AdapterResult(self.name, False, 1, "", str(exc), f"Ollama request failed: {exc}")


class CapabilityRegistry:
    """Combines static capability specs with live provider probes and natural-language routing."""

    def __init__(self, adapters: Dict[str, BaseAgentAdapter]):
        self.adapters = adapters

    def list_capabilities(self, probes: List[Dict[str, str]]) -> List[Dict[str, Any]]:
        probe_map = {p["agent"]: p for p in probes}
        out: List[Dict[str, Any]] = []
        for cid, spec in CAPABILITY_SPECS.items():
            if cid not in self.adapters:
                continue
            p = probe_map.get(cid, {})
            out.append(
                {
                    "id": spec.id,
                    "name": spec.display_name,
                    "kind": spec.kind,
                    "capabilities": list(spec.capabilities),
                    "access_tier": spec.access_tier,
                    "modes": list(spec.modes),
                    "description": spec.description,
                    "available": p.get("available") == "true",
                    "installed": p.get("installed") == "true",
                    "authenticated": p.get("authenticated") == "true",
                    "auth_status": p.get("auth_status", "Unknown"),
                    "version": p.get("version", ""),
                }
            )
        return out

    def route_objective(
        self,
        goal: str,
        project: Dict[str, Any],
        probes: List[Dict[str, str]],
        requested_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Determine the safest capable local provider(s) and execution mode for an ordinary request."""
        txt = (goal or "").strip()
        low = txt.lower()
        ready = {p["agent"] for p in probes if p.get("available") == "true"}
        is_git = (project.get("kind") or "git") == "git"

        is_data = bool(re.search(r"\b(csv|tsv|json|dataset|metrics|telemetry|chart|statistics|average|mean|median|data analysis|analyze data|profile)\b", low))
        is_docs = bool(re.search(r"\b(summariz|document|markdown|notes|inventory|list files|read files|extract|report|search files|outline)\b", low))
        is_ui = bool(re.search(r"\b(ui|ux|design|layout|css|html|dashboard|frontend|responsive|component)\b", low))
        is_code_write = bool(re.search(r"\b(implement|refactor|fix bug|patch|add feature|write code|create module|edit file|update code|add test)\b", low))

        if is_data and "local_data" in self.adapters:
            category = "data_analysis"
            agents = ["local_data"]
            mode = requested_mode if requested_mode in ("read_only", "deliverable_dir") else "deliverable_dir"
            reason = "Selected built-in Local Data Analyzer to profile workspace CSV/JSON files offline cleanly."
        elif is_docs and not is_code_write and "local_files" in self.adapters:
            category = "doc_processing"
            agents = ["local_files"]
            mode = requested_mode if requested_mode in ("read_only", "deliverable_dir") else "deliverable_dir"
            reason = "Selected built-in Local File & Docs engine to summarize files without cloud usage."
        elif is_ui and any(a in ready for a in ("antigravity", "codex")):
            category = "ui_design"
            agents = [a for a in ("antigravity", "codex") if a in ready]
            default_write = "worktree_write" if (is_git and project.get("default_mode") == "worktree_write") else "read_only"
            mode = requested_mode or (default_write if is_code_write else "read_only")
            reason = "Selected ready UI-capable agent(s) based on live availability."
        elif is_code_write and is_git:
            category = "software_dev"
            agents = [a for a in ("codex", "antigravity", "claude") if a in ready][:2]
            if not agents:
                agents = ["local_files"]
                mode = "read_only"
                reason = "No coding CLI authenticated; routed safely to built-in Local File inspection."
            else:
                mode = requested_mode or ("worktree_write" if project.get("default_mode") == "worktree_write" else "worktree_write")
                reason = "Selected ready coding agent(s) in isolated Git worktree mode (Owner gate applies if restricted)."
        else:
            category = "research_and_inspection"
            cli_ready = [a for a in ("codex", "antigravity", "claude") if a in ready]
            if cli_ready:
                agents = cli_ready[:2]
                mode = requested_mode if requested_mode in ("read_only", "deliverable_dir") else "read_only"
                reason = "Selected ready agent(s) for read-only / deliverable-safe analysis."
            elif "local_ollama" in ready:
                category = "offline_reasoning"
                agents = ["local_ollama"]
                mode = requested_mode if requested_mode in ("read_only", "deliverable_dir") else "deliverable_dir"
                reason = "External CLIs unavailable; routed to local Ollama."
            else:
                category = "doc_processing"
                agents = ["local_files"]
                mode = requested_mode if requested_mode in ("read_only", "deliverable_dir") else "deliverable_dir"
                reason = "External CLIs offline/unauthenticated; routed safely to built-in Local Files engine."

        if not is_git and mode == "worktree_write":
            mode = "deliverable_dir"
            reason += " (Switched from worktree_write to deliverable_dir because workspace is non-Git.)"

        short_title = (txt.splitlines()[0] if txt else category)[:68]
        plan = [
            {
                "title": f"[{ag}] {short_title}",
                "agent": ag,
                "mode": mode,
                "role": category,
                "prompt": txt,
            }
            for ag in agents
        ]
        return {
            "category": category,
            "mode": mode,
            "agents": agents,
            "reason": reason,
            "tasks_plan": plan,
            "plan_hash": hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:12],
        }
