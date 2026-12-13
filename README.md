# EMPEROR — Local-First AI Workspace & Command Centre

**EMPEROR** is a lightweight, local-first AI workspace for Windows built on the Python 3.12 standard library. Describe what you need in plain English from one clean monochrome interface—inspect code, summarize documents, analyze CSV/JSON data, save deliverables, and coordinate local or CLI AI agents under strict Owner approval gates.

> **Security first:** Bound strictly to `127.0.0.1`, zero telemetry, no cloud database, no automatic API spending, and explicit Owner approvals before risky actions or repository writes.

---

## Key Capabilities

- **One Natural-Language Command Interface (`Auto (Smart)`):** Routes requests automatically across built-in offline engines and installed AI CLIs based on real availability—or click **Preview Plan** before running.
- **Built-In Offline Tools (Zero Accounts, Zero Pip Dependencies):**
  - **Local Files & Docs (`local_files`):** Safely scans workspace files (ignoring secrets like `.env`, `certs/`, `data/`, `.git/`) and writes Markdown summary reports.
  - **Local Data Analyzer (`local_data`):** Profiles CSV, TSV, and JSON datasets using Python stdlib statistics, outputting Markdown reports, JSON metrics, and monochrome SVG bar charts.
  - **Optional Ollama (`local_ollama`):** Uses `http://127.0.0.1:11434` if Ollama is running locally (gracefully reports `Offline` when stopped).
- **Multi-Agent CLI Coordination (Optional):** Coordinates authenticated **OpenAI Codex CLI**, **Google Antigravity CLI (`agy`)**, and **Anthropic Claude Code CLI** in parallel with **isolated Git worktrees**, `AGENTS.md` immutability enforcement, conflict detection, and independent cross-agent review.
- **Results-First & Evidence-Based Verification:** Agent completion marks tasks `Needs check` (`needs_verification`). `Verified` requires objective passing evidence (lint/tests/review). Generated artifacts live strictly inside `deliverables/<task_id>/` with traversal-protected preview and attachment download.
- **Search, Retry & Saved Workflows:** Full-text search (`SQLite FTS5`) across tasks and deliverables, 1-click **Retry**, non-Git folder workspace registration, and reusable workflow templates.
- **ChatGPT Commander Handoff (`Copy Brief`):** On ChatGPT Free/Plus or localhost-only setups without public tunnels, click **Copy Brief**, paste into ChatGPT, and paste ChatGPT's reply (including fenced ```` ```json ```` plans) straight back into EMPEROR.

---

## Windows Setup Instructions

### Requirements
- **Windows 10/11** with **Python 3.12+** (`py -3.12 --version`)
- **Git for Windows** (`git --version`)
- **Zero Python `pip install` packages required** — EMPEROR runs cleanly on Python 3.12's standard library.

### Quick Start
1. Clone this repository:
   ```powershell
   git clone <your-repo-url> emperor-command-centre
   cd emperor-command-centre
   ```
2. Launch EMPEROR:
   ```powershell
   .\start_command_centre.bat
   ```
   Or via PowerShell:
   ```powershell
   py -3.12 run_command_centre.py
   ```
3. Open **http://127.0.0.1:8787/** in your browser (opens automatically unless `--no-browser` is passed).
4. Click **How to Use** in the top bar for a quick 4-step walkthrough, or **Settings & Access → Register a local folder or repository** to add any Git repo or plain folder.

### Optional CLI Integrations
EMPEROR works offline out of the box with `local_files` and `local_data`. To unlock external coding agents or linting, install and sign in to any of these separately:
- **OpenAI Codex CLI:** `codex login`
- **Google Antigravity CLI:** `agy login`
- **Anthropic Claude Code:** `claude` -> `/login`
- **Ollama (local offline LLM):** Run Ollama on `http://127.0.0.1:11434`
- **Ruff (code lint checks during independent reviews):** `ruff` on `PATH` or `%USERPROFILE%\.local\bin\ruff.exe`

To pre-configure local workspaces without committing paths, copy [projects.example.json](projects.example.json) to `data/projects.json` (gitignored) or set `EMPEROR_PROJECTS_FILE`.

---

## Security & Architecture Highlights

- **Localhost Only:** Listens on `127.0.0.1:8787` with `HttpOnly; SameSite=Strict` browser session cookies. Authentication tokens stay in `data/auth_token.txt` (gitignored) and are never displayed in the UI or health endpoints.
- **Owner Approval Gates:** Commands involving package installs, `git push`, `rm -rf`, `.env`/secret paths, `AGENTS.md` edits, or disallowed writes pause as `awaiting_approval` until approved by the Owner in the UI.
- **Path-Confined Deliverables:** Every deliverable is restricted inside `deliverables/<task_id>/` via canonical path resolution (`resolve_deliverable_path`) and downloaded with `X-Content-Type-Options: nosniff` and `Content-Disposition: attachment`.
- **MCP Endpoint:** Local Streamable HTTP (`POST /mcp`, protected by Bearer or OAuth 2.1 + S256 PKCE) and `--mcp-stdio` (`py -3.12 run_command_centre.py --mcp-stdio`) for compatible local MCP clients.

---

## Running Tests & Lint

```powershell
py -3.12 -m unittest discover -s tests -v
ruff check --select E4,E7,E9,F .
```

## License

Released under the [MIT License](LICENSE).
