import json
from pathlib import Path
import sys
from typing import Any, Dict, List

from command_centre.orchestrator import CommandCentreOrchestrator


MCP_PROTOCOL_VERSION = "2025-03-26"


def build_mcp_tools() -> List[Dict[str, Any]]:
    """Declarative MCP tool catalog exposed to ChatGPT (Strategic Commander)."""
    return [
        {
            "name": "list_projects",
            "description": "List registered workspaces, default execution modes, and test commands.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "get_project_context",
            "description": "Read a project's locked AGENTS.md instructions and Beads status.",
            "inputSchema": {
                "type": "object",
                "properties": {"project_id": {"type": "string"}},
                "required": ["project_id"],
            },
        },
        {
            "name": "get_emperor_brief",
            "description": "Build a concise Commander context brief (project AGENTS.md, ready agents, pending approvals/conflicts).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "goal": {"type": "string"},
                },
                "required": ["project_id"],
            },
        },
        {
            "name": "probe_agents",
            "description": "Check local availability, authentication state, and versions of all registered providers.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "list_capabilities",
            "description": "List all registered agents and local tools with capabilities, access tiers, and real availability.",
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "smart_run",
            "description": "Automatically route a natural-language objective to the best capable ready provider/mode, with optional plan preview.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "goal": {"type": "string"},
                    "mode": {"type": "string", "enum": ["read_only", "deliverable_dir", "worktree_write"]},
                    "preview_only": {"type": "boolean", "default": False},
                    "wait": {"type": "boolean", "default": True},
                },
                "required": ["project_id", "goal"],
            },
        },
        {
            "name": "create_task",
            "description": "Assign a task to a single specialist CLI agent (codex, claude, or antigravity). Risky tasks pause for Owner approval.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "title": {"type": "string"},
                    "prompt": {"type": "string"},
                    "agent": {"type": "string", "enum": ["codex", "claude", "antigravity"]},
                    "mode": {"type": "string", "enum": ["read_only", "deliverable_dir", "worktree_write"], "default": "read_only"},
                    "role": {"type": "string", "default": "specialist"},
                    "wait": {"type": "boolean", "default": True},
                },
                "required": ["project_id", "title", "prompt", "agent"],
            },
        },
        {
            "name": "delegate_goal",
            "description": "Delegate a strategic goal across multiple subordinate agents in controlled parallel execution, detecting conflicts and optionally triggering an independent review.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "goal": {"type": "string"},
                    "agents": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["codex", "claude", "antigravity"]},
                    },
                    "mode": {"type": "string", "enum": ["read_only", "deliverable_dir", "worktree_write"], "default": "read_only"},
                    "reviewer_agent": {"type": "string", "enum": ["codex", "claude", "antigravity", "auto"]},
                    "wait": {"type": "boolean", "default": True},
                },
                "required": ["project_id", "goal"],
            },
        },
        {
            "name": "run_emperor_workflow",
            "description": "Execute the full Emperor lifecycle: context check -> task execution -> lint & tests -> independent cross-agent review -> conflict/approval gating.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "goal": {"type": "string"},
                    "mode": {"type": "string", "enum": ["read_only", "deliverable_dir", "worktree_write"], "default": "read_only"},
                    "agents": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["codex", "claude", "antigravity"]},
                    },
                    "tasks_plan": {"type": "array", "items": {"type": "object"}},
                    "wait": {"type": "boolean", "default": True},
                },
                "required": ["project_id", "goal"],
            },
        },
        {
            "name": "list_tasks",
            "description": "List or full-text search Command Centre tasks and goal delegations.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "project_id": {"type": "string"},
                    "status": {"type": "string"},
                    "limit": {"type": "integer", "default": 25},
                },
            },
        },
        {
            "name": "retry_task",
            "description": "Retry a completed, failed, or cancelled task while preserving history and risk checks.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "mode": {"type": "string", "enum": ["read_only", "deliverable_dir", "worktree_write"]},
                    "agent": {"type": "string", "enum": ["codex", "claude", "antigravity"]},
                    "wait": {"type": "boolean", "default": True},
                },
                "required": ["task_id"],
            },
        },
        {
            "name": "list_deliverables",
            "description": "List generated deliverables/artifacts recorded for a task ID.",
            "inputSchema": {
                "type": "object",
                "properties": {"task_id": {"type": "string"}},
                "required": ["task_id"],
            },
        },
        {
            "name": "register_project",
            "description": "Register a local Git repo or non-Git folder workspace with safe default execution mode.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "name": {"type": "string"},
                    "path": {"type": "string"},
                    "default_mode": {"type": "string", "enum": ["read_only", "deliverable_dir", "worktree_write"], "default": "read_only"},
                    "test_command": {"type": "string"},
                    "description": {"type": "string"},
                },
                "required": ["project_id", "name", "path"],
            },
        },
        {
            "name": "get_task_status",
            "description": "Get full status, summary, recommendation, and recent logs for a task ID.",
            "inputSchema": {
                "type": "object",
                "properties": {"task_id": {"type": "string"}},
                "required": ["task_id"],
            },
        },
        {
            "name": "get_worktree_diff",
            "description": "Inspect changed/untracked files and git diff inside a task's isolated worktree.",
            "inputSchema": {
                "type": "object",
                "properties": {"task_id": {"type": "string"}},
                "required": ["task_id"],
            },
        },
        {
            "name": "cancel_task",
            "description": "Cancel a queued or running task and terminate its subprocess.",
            "inputSchema": {
                "type": "object",
                "properties": {"task_id": {"type": "string"}},
                "required": ["task_id"],
            },
        },
        {
            "name": "run_independent_review",
            "description": "Trigger independent cross-agent review, ruff lint, and test verification for a completed task.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "reviewer_agent": {"type": "string", "enum": ["codex", "claude", "antigravity", "auto"]},
                },
                "required": ["task_id"],
            },
        },
        {
            "name": "pack_repo_context",
            "description": "Generate an isolated Repomix markdown snapshot in Command-Centre/logs/ without modifying the target project.",
            "inputSchema": {
                "type": "object",
                "properties": {"project_id": {"type": "string"}},
                "required": ["project_id"],
            },
        },
        {
            "name": "list_approvals",
            "description": "List pending or decided Owner approval gates (only the Owner can approve via local UI/API).",
            "inputSchema": {
                "type": "object",
                "properties": {"status": {"type": "string"}},
            },
        },
        {
            "name": "list_conflicts",
            "description": "List unresolved or resolved conflicts between specialist agent recommendations.",
            "inputSchema": {
                "type": "object",
                "properties": {"status": {"type": "string"}},
            },
        },
    ]


class CommandCentreMCPHandler:
    """Handles MCP JSON-RPC 2.0 requests for both Streamable HTTP (/mcp) and stdio."""

    def __init__(self, orchestrator: CommandCentreOrchestrator):
        self.orchestrator = orchestrator

    def handle_rpc(self, req: Dict[str, Any]) -> Dict[str, Any]:
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if not isinstance(method, str):
            return self._error(req_id, -32600, "Invalid Request: missing method.")

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "ai-command-centre",
                        "version": "0.2.0",
                    },
                },
            }

        if method in ("notifications/initialized", "notifications/cancelled"):
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": build_mcp_tools()},
            }

        if method == "tools/call":
            tool_name = params.get("name")
            args = params.get("arguments") or {}
            if not isinstance(tool_name, str) or not isinstance(args, dict):
                return self._error(req_id, -32602, "Invalid params for tools/call.")
            try:
                payload = self._dispatch_tool(tool_name, args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                        "isError": True,
                    },
                }

        return self._error(req_id, -32601, f"Method not found: {method}")

    def _dispatch_tool(self, name: str, args: Dict[str, Any]) -> Any:
        if name == "list_projects":
            return {"projects": self.orchestrator.store.list_projects()}

        if name == "get_project_context":
            return self.orchestrator.get_project_context(str(args["project_id"]))

        if name == "get_emperor_brief":
            return self.orchestrator.build_emperor_brief(
                str(args["project_id"]), str(args.get("goal", ""))
            )

        if name == "probe_agents":
            return {"agents": self.orchestrator.probe_agents()}

        if name == "list_capabilities":
            return {"capabilities": self.orchestrator.list_capabilities()}

        if name == "smart_run":
            return self.orchestrator.smart_run(
                project_id=str(args["project_id"]),
                goal=str(args["goal"]),
                mode=args.get("mode"),
                preview_only=bool(args.get("preview_only", False)),
                wait=bool(args.get("wait", True)),
            )

        if name == "create_task":
            wait = bool(args.get("wait", True))
            return self.orchestrator.submit_task(
                project_id=str(args["project_id"]),
                title=str(args["title"]),
                prompt=str(args["prompt"]),
                agent=str(args["agent"]),
                mode=str(args.get("mode", "read_only")),
                role=str(args.get("role", "specialist")),
                run_async=(not wait),
            )

        if name == "delegate_goal":
            return self.orchestrator.delegate_goal(
                project_id=str(args["project_id"]),
                goal=str(args["goal"]),
                agents=args.get("agents"),
                mode=str(args.get("mode", "read_only")),
                reviewer_agent=args.get("reviewer_agent"),
                wait=bool(args.get("wait", True)),
            )

        if name == "run_emperor_workflow":
            return self.orchestrator.run_emperor_workflow(
                project_id=str(args["project_id"]),
                goal=str(args["goal"]),
                mode=str(args.get("mode", "read_only")),
                tasks_plan=args.get("tasks_plan"),
                agents=args.get("agents"),
                wait=bool(args.get("wait", True)),
            )

        if name == "list_tasks":
            return {
                "tasks": self.orchestrator.store.list_tasks(
                    limit=int(args.get("limit", 25)),
                    status=args.get("status"),
                    project_id=args.get("project_id"),
                    query=args.get("query"),
                )
            }

        if name == "retry_task":
            return self.orchestrator.retry_task(
                task_id=str(args["task_id"]),
                mode=args.get("mode"),
                agent=args.get("agent"),
                run_async=(not bool(args.get("wait", True))),
            )

        if name == "list_deliverables":
            tid = str(args["task_id"])
            if not self.orchestrator.store.get_task(tid):
                raise ValueError(f"Unknown task '{tid}'.")
            return {"deliverables": self.orchestrator.store.list_deliverables(tid)}

        if name == "register_project":
            return {
                "project": self.orchestrator.register_project(
                    project_id=str(args["project_id"]),
                    name=str(args["name"]),
                    path=str(args["path"]),
                    test_command=str(args.get("test_command", "")),
                    default_mode=str(args.get("default_mode", "read_only")),
                    description=str(args.get("description", "")),
                )
            }

        if name == "get_task_status":
            tid = str(args["task_id"])
            task = self.orchestrator.store.get_task(tid)
            if not task:
                raise ValueError(f"Unknown task '{tid}'.")
            return {
                "task": task,
                "logs": self.orchestrator.store.get_logs(tid),
                "reviews": self.orchestrator.store.list_reviews(tid),
                "deliverables": self.orchestrator.store.list_deliverables(tid),
            }

        if name == "get_worktree_diff":
            return self.orchestrator.get_task_diff(str(args["task_id"]))

        if name == "cancel_task":
            res = self.orchestrator.cancel_task(str(args["task_id"]))
            if not res:
                raise ValueError(f"Unknown task '{args['task_id']}'.")
            return res

        if name == "run_independent_review":
            return self.orchestrator.run_independent_review(
                task_id=str(args["task_id"]),
                reviewer_agent=args.get("reviewer_agent"),
            )

        if name == "pack_repo_context":
            pid = str(args["project_id"])
            proj = self.orchestrator.store.get_project(pid)
            if not proj:
                raise ValueError(f"Unknown project '{pid}'.")
            out_file = self.orchestrator.config.logs_dir / f"{pid}_repomix.md"
            return self.orchestrator.toolkit.pack_with_repomix(Path(proj["path"]), out_file)

        if name == "list_approvals":
            return {"approvals": self.orchestrator.store.list_approvals(status=args.get("status"))}

        if name == "list_conflicts":
            return {"conflicts": self.orchestrator.store.list_conflicts(status=args.get("status"))}

        raise ValueError(f"Unknown MCP tool: {name}")

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }

    def serve_stdio(self) -> None:
        """Run JSON-RPC 2.0 MCP server over stdin/stdout for local MCP hosts."""
        for line in sys.stdin:
            clean = line.strip()
            if not clean:
                continue
            try:
                req = json.loads(clean)
            except json.JSONDecodeError:
                resp = self._error(None, -32700, "Parse error")
            else:
                if "id" not in req and str(req.get("method", "")).startswith("notifications/"):
                    continue
                resp = self.handle_rpc(req)
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
