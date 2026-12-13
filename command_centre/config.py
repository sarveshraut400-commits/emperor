from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
from typing import Dict, List


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"
WORKTREES_DIR = BASE_DIR / "worktrees"
DELIVERABLES_DIR = BASE_DIR / "deliverables"
DB_PATH = DATA_DIR / "command_centre.db"
TOKEN_PATH = DATA_DIR / "auth_token.txt"
LOCAL_PROJECTS_FILE = DATA_DIR / "projects.json"


def _load_default_projects() -> Dict[str, Dict[str, str]]:
    """
    Load optional workspace presets from gitignored local config or env vars
    without embedding machine-specific personal paths in source control.
    """
    env_file = os.environ.get("EMPEROR_PROJECTS_FILE", "").strip()
    candidates = [Path(env_file)] if env_file else []
    candidates.append(LOCAL_PROJECTS_FILE)
    for cand in candidates:
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return {
        "command-centre": {
            "name": "EMPEROR Workspace",
            "path": str(BASE_DIR),
            "test_command": "py -3.12 -m unittest discover -s tests -q",
            "default_mode": "read_only",
        }
    }


def _find_exe(names: List[str], fallbacks: List[str]) -> str:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for fb in fallbacks:
        expanded = os.path.expandvars(fb)
        if os.path.exists(expanded):
            return expanded
    return names[0]


@dataclass
class CommandCentreConfig:
    host: str = "127.0.0.1"
    port: int = 8787
    max_concurrent_agents: int = 2  # Conservative default for 16 GB RAM laptop
    max_task_timeout_sec: int = 300
    max_log_lines: int = 400
    data_dir: Path = DATA_DIR
    logs_dir: Path = LOGS_DIR
    worktrees_dir: Path = WORKTREES_DIR
    deliverables_dir: Path = DELIVERABLES_DIR
    db_path: Path = DB_PATH
    token_path: Path = TOKEN_PATH
    default_projects: Dict[str, Dict[str, str]] = field(
        default_factory=_load_default_projects
    )

    def resolve_tool_paths(self) -> Dict[str, str]:
        local = os.environ.get("LOCALAPPDATA", "")
        user = os.environ.get("USERPROFILE", "")
        appdata = os.environ.get("APPDATA", "")
        return {
            "codex": _find_exe(
                ["codex.exe", "codex"],
                [rf"{local}\Programs\OpenAI\Codex\bin\codex.exe"],
            ),
            "claude": _find_exe(
                ["claude.exe", "claude"],
                [rf"{user}\.local\bin\claude.exe"],
            ),
            "agy": _find_exe(
                ["agy.exe", "agy"],
                [rf"{local}\agy\bin\agy.exe"],
            ),
            "bd": _find_exe(
                ["bd.cmd", "bd.exe", "bd.ps1", "bd"],
                [rf"{appdata}\npm\bd.cmd", rf"{appdata}\npm\bd.ps1"],
            ),
            "repomix": _find_exe(
                ["repomix.cmd", "repomix.exe", "repomix.ps1", "repomix"],
                [rf"{appdata}\npm\repomix.cmd", rf"{appdata}\npm\repomix.ps1"],
            ),
            "ruff": _find_exe(
                ["ruff.exe", "ruff"],
                [rf"{user}\.local\bin\ruff.exe"],
            ),
            "git": _find_exe(
                ["git.exe", "git"],
                [r"C:\Program Files\Git\cmd\git.exe"],
            ),
            "ollama": _find_exe(
                ["ollama.exe", "ollama"],
                [rf"{local}\Programs\Ollama\ollama.exe"],
            ),
        }

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
        self.deliverables_dir.mkdir(parents=True, exist_ok=True)
