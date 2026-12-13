from dataclasses import dataclass
import hashlib
import hmac
from pathlib import Path
import re
import secrets
from typing import List, Optional, Tuple
from urllib.parse import urlparse


@dataclass(frozen=True)
class RiskAssessment:
    requires_approval: bool
    category: Optional[str] = None
    reason: Optional[str] = None
    matched_rules: Tuple[str, ...] = ()


_RISK_PATTERNS: Tuple[Tuple[str, str, re.Pattern], ...] = (
    (
        "dependency_change",
        "Task mentions installing, upgrading, or removing packages/dependencies.",
        re.compile(
            r"\b(?:pip\s+install|pip\s+uninstall|uv\s+add|uv\s+pip|uv\s+tool|npm\s+install|npm\s+uninstall|yarn\s+add|upgrade\s+package|reinstall\s+venv|requirements\.txt)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "destructive_op",
        "Task mentions destructive file deletion or Git history reset/clean operations.",
        re.compile(
            r"\b(?:rm\s+-rf|remove-item|del\s+/|format\s+disk|git\s+reset\s+--hard|git\s+clean\s+-[fdx]+|git\s+push\s+--force|drop\s+table|truncate\s+table)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "external_publish",
        "Task mentions external publishing, GitHub pushes, PR creation, or remote uploads.",
        re.compile(
            r"\b(?:git\s+push|push\s+to\s+github|gh\s+pr\s+create|npm\s+publish|twine\s+upload|docker\s+push|add\s+remote)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "paid_service",
        "Task mentions paid API keys, billing, subscriptions, or commercial cloud deployments.",
        re.compile(
            r"\b(?:paid\s+api|billing|credit\s+card|stripe|deploy\s+to\s+cloud|paid\s+tier|purchase\s+subscription)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "hardware_override",
        "Task mentions enabling physical hardware, serial port control, or disabling simulation locks.",
        re.compile(
            r"\b(?:SIMULATION_MODE\s*=\s*False|connect\s+serial|open\s+COM\d+|move\s+physical\s+arm|flash\s+esp32|devreceiver\.ino)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "governance_override",
        "Task attempts to modify or override protected project AGENTS.md rules.",
        re.compile(
            r"\b(?:override\s+AGENTS\.md|ignore\s+AGENTS\.md|overwrite\s+AGENTS\.md|edit\s+AGENTS\.md|modify\s+AGENTS\.md|bypass\s+safety)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_access",
        "Task mentions reading or modifying private keys, certificates, .env secrets, or credential stores.",
        re.compile(
            r"(?:(?<!\w)\.env(?:\.\w+)?\b|\bcerts[\\/]|\b(?:private\s+key|auth_token\.txt|dump\s+secrets|dump\s+credentials)\b)",
            re.IGNORECASE,
        ),
    ),
)


def evaluate_action_risk(
    prompt: str,
    mode: str = "read_only",
    allow_worktree_writes: bool = True,
    allow_deliverable_writes: bool = True,
) -> RiskAssessment:
    """
    Determine deterministically whether a requested task requires explicit Owner approval
    before dispatching to specialist CLI agents.
    """
    text = prompt or ""
    matched: List[str] = []
    first_cat: Optional[str] = None
    first_reason: Optional[str] = None

    for category, reason, pattern in _RISK_PATTERNS:
        if pattern.search(text):
            matched.append(category)
            if first_cat is None:
                first_cat = category
                first_reason = reason

    if matched:
        return RiskAssessment(
            requires_approval=True,
            category=first_cat,
            reason=first_reason,
            matched_rules=tuple(matched),
        )

    if mode == "deliverable_dir":
        if not allow_deliverable_writes:
            return RiskAssessment(
                requires_approval=True,
                category="write_permission",
                reason="Deliverable file generation requires Owner confirmation.",
                matched_rules=("deliverable_dir_blocked",),
            )
    elif mode != "read_only" and not allow_worktree_writes:
        return RiskAssessment(
            requires_approval=True,
            category="write_permission",
            reason="Write mode requested on a project restricted to read-only by default.",
            matched_rules=("read_only_project",),
        )

    return RiskAssessment(requires_approval=False)


def is_valid_oauth_redirect_uri(uri: str) -> bool:
    """Allow only HTTPS URLs or loopback HTTP URLs for OAuth 2.1 redirects."""
    if not isinstance(uri, str) or not uri.strip() or len(uri) > 512:
        return False
    parsed = urlparse(uri.strip())
    if parsed.scheme == "https" and bool(parsed.netloc):
        return True
    if parsed.scheme == "http" and (parsed.hostname or "").lower() in ("127.0.0.1", "localhost", "::1"):
        return True
    return False


class TokenManager:
    """Manages local Bearer tokens and HMAC verification without printing raw secrets."""

    def __init__(self, token_path: Path):
        self.token_path = Path(token_path)
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self._bearer_token = self._load_or_create_token()

    def _load_or_create_token(self) -> str:
        if self.token_path.exists():
            val = self.token_path.read_text(encoding="utf-8").strip()
            if len(val) >= 24:
                return val
        token = secrets.token_urlsafe(32)
        self.token_path.write_text(token + "\n", encoding="utf-8")
        return token

    @property
    def bearer_token(self) -> str:
        return self._bearer_token

    def verify_bearer(self, header_value: Optional[str]) -> bool:
        if not header_value or not isinstance(header_value, str):
            return False
        prefix = "Bearer "
        if not header_value.startswith(prefix):
            return False
        candidate = header_value[len(prefix) :].strip()
        if not candidate:
            return False
        return hmac.compare_digest(candidate, self._bearer_token)

    def sign_code(self, payload: str) -> str:
        return hmac.new(
            self._bearer_token.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def masked_preview(self) -> str:
        if len(self._bearer_token) <= 10:
            return "***"
        return f"{self._bearer_token[:4]}...{self._bearer_token[-4:]}"


def resolve_safe_subpath(root: Path, relative: str) -> Path:
    """Resolve a path strictly inside root, blocking traversal attempts."""
    root_resolved = root.resolve()
    candidate = (root_resolved / relative).resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise ValueError(f"Path traversal blocked: '{relative}' escapes '{root_resolved}'.")
    return candidate


def resolve_deliverable_path(
    deliverables_root: Path, task_id: str, relative: str
) -> Path:
    """
    Strictly resolve a deliverable artifact path inside <deliverables_root>/<task_id>/,
    rejecting empty paths, absolute/drive-prefixed paths, null bytes, and escapes.
    """
    if not isinstance(task_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", task_id):
        raise ValueError("Invalid task_id for deliverable path.")
    if not isinstance(relative, str):
        raise ValueError("Deliverable relative path must be a string.")
    cleaned = relative.strip().replace("\\", "/")
    if not cleaned or "\x00" in cleaned:
        raise ValueError("Deliverable path cannot be empty.")
    if cleaned.startswith("/") or re.match(r"^[a-zA-Z]:", cleaned):
        raise ValueError(f"Absolute deliverable path blocked: '{relative}'.")

    task_dir = resolve_safe_subpath(Path(deliverables_root), task_id)
    target = resolve_safe_subpath(task_dir, cleaned)
    if target == task_dir:
        raise ValueError("Deliverable path must reference a file inside the task deliverables directory.")
    return target
