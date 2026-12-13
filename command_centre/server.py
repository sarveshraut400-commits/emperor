import base64
import hashlib
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse

from command_centre.mcp_server import CommandCentreMCPHandler
from command_centre.orchestrator import CommandCentreOrchestrator
from command_centre.security import TokenManager, is_valid_oauth_redirect_uri


_DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>EMPEROR — Command Centre</title>
<style>
  :root {
    color-scheme: dark;
    scrollbar-color: #292929 #080808;
    scrollbar-width: thin;
    --bg: #080808;
    --bg-secondary: #101010;
    --surface: #171717;
    --surface-hover: #1d1d1d;
    --border: #292929;
    --border-strong: #3d3d3d;
    --text: #F2F2F2;
    --text-secondary: #999999;
    --text-muted: #666666;
    --blue: #3B82F6;
    --blue-soft: rgba(59, 130, 246, 0.14);
    --green: #22C55E;
    --green-soft: rgba(34, 197, 94, 0.14);
    --amber: #F59E0B;
    --amber-soft: rgba(245, 158, 11, 0.14);
    --red: #EF4444;
    --red-soft: rgba(239, 68, 68, 0.14);
    --purple: #A855F7;
    --purple-soft: rgba(168, 85, 247, 0.14);
    --mono: ui-monospace, "Cascadia Mono", Consolas, monospace;
    --sans: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
  }

  * { box-sizing: border-box; }

  html, body {
    margin: 0;
    padding: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    font-size: 14px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }

  button, input, select, textarea {
    font-family: inherit;
    font-size: inherit;
    color: inherit;
  }

  /* Top bar */
  .topbar {
    position: sticky;
    top: 0;
    z-index: 20;
    background: rgba(8, 8, 8, 0.92);
    backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--border);
  }
  .topbar-inner {
    max-width: 960px;
    margin: 0 auto;
    padding: 12px 20px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
  }
  .brand-group {
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
  }
  .brand {
    font-size: 0.85rem;
    font-weight: 600;
    letter-spacing: 0.14em;
    color: var(--text);
    white-space: nowrap;
  }
  .divider-v {
    width: 1px;
    height: 16px;
    background: var(--border);
  }
  .proj-select {
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 0.84rem;
    color: var(--text);
    cursor: pointer;
    max-width: 240px;
    text-overflow: ellipsis;
    overflow: hidden;
    white-space: nowrap;
  }
  .proj-select:focus {
    outline: none;
    border-color: var(--blue);
  }

  .nav-right {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .agent-strip {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  .agent-chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    font-size: 0.78rem;
    color: var(--text-secondary);
    cursor: pointer;
    transition: border-color 0.15s ease, color 0.15s ease;
  }
  .agent-chip:hover {
    border-color: var(--border-strong);
    color: var(--text);
  }
  .agent-chip.working {
    border-color: rgba(59, 130, 246, 0.45);
    color: var(--text);
  }
  .dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    flex-shrink: 0;
    background: var(--text-muted);
  }
  .dot.ok { background: var(--green); }
  .dot.warn { background: var(--amber); }
  .dot.bad { background: var(--red); }
  .dot.blue { background: var(--blue); }

  .icon-btn {
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 5px 11px;
    font-size: 0.8rem;
    color: var(--text-secondary);
    cursor: pointer;
    transition: border-color 0.15s ease, color 0.15s ease;
  }
  .icon-btn:hover {
    border-color: var(--border-strong);
    color: var(--text);
  }

  /* Main Workspace */
  .workspace {
    max-width: 820px;
    margin: 0 auto;
    padding: 36px 20px 72px;
    display: flex;
    flex-direction: column;
    gap: 28px;
  }

  /* Conditional Attention Zone (Approvals / Conflicts) */
  .attention-zone {
    display: none;
    flex-direction: column;
    gap: 10px;
  }
  .attention-zone.visible { display: flex; }
  .attention-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-left: 3px solid var(--amber);
    border-radius: 10px;
    padding: 14px 16px;
  }
  .attention-card.conflict { border-left-color: var(--red); }
  .attention-head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    margin-bottom: 6px;
  }
  .attention-title { font-weight: 600; font-size: 0.9rem; color: var(--text); }
  .attention-desc { font-size: 0.82rem; color: var(--text-secondary); margin-bottom: 10px; }

  /* Central Command Composer */
  .composer {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    overflow: hidden;
    transition: border-color 0.15s ease;
  }
  .composer:focus-within {
    border-color: var(--border-strong);
  }
  .composer textarea {
    width: 100%;
    min-height: 108px;
    padding: 18px 20px 12px;
    background: transparent;
    border: none;
    resize: vertical;
    font-size: 0.96rem;
    line-height: 1.55;
    color: var(--text);
  }
  .composer textarea::placeholder { color: var(--text-muted); }
  .composer textarea:focus { outline: none; }

  .composer-hint {
    display: none;
    margin: 0 20px 10px;
    padding: 7px 10px;
    border-radius: 8px;
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    font-size: 0.8rem;
    color: var(--text-secondary);
  }
  .composer-hint.visible { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .composer-hint.blue { border-color: rgba(59, 130, 246, 0.35); color: #93C5FD; }
  .composer-hint.err { border-color: rgba(239, 68, 68, 0.4); color: #FCA5A5; }
  .composer-hint.ok { border-color: rgba(34, 197, 94, 0.35); color: #86EFAC; }

  .composer-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    padding: 10px 14px;
    background: var(--bg-secondary);
    border-top: 1px solid var(--border);
  }
  .bar-left, .bar-right {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }

  .ctrl-select {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 0.8rem;
    color: var(--text-secondary);
    cursor: pointer;
  }
  .ctrl-select:hover, .ctrl-select:focus {
    outline: none;
    border-color: var(--border-strong);
    color: var(--text);
  }

  .agent-toggles {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 2px;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
  }
  .ag-toggle {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 4px 8px;
    border-radius: 6px;
    font-size: 0.77rem;
    color: var(--text-muted);
    cursor: pointer;
    user-select: none;
    transition: background 0.12s ease, color 0.12s ease;
  }
  .ag-toggle input { display: none; }
  .ag-toggle.checked {
    background: var(--surface);
    color: var(--text);
  }
  .ag-toggle.unauth { opacity: 0.6; }

  /* Buttons & Pills */
  .btn {
    padding: 7px 13px;
    border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    font-size: 0.81rem;
    font-weight: 500;
    cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease;
  }
  .btn:hover { background: var(--surface-hover); border-color: var(--border-strong); }
  .btn.ghost {
    background: transparent;
    border-color: transparent;
    color: var(--text-secondary);
  }
  .btn.ghost:hover { background: var(--surface); color: var(--text); border-color: var(--border); }
  .btn.primary {
    background: var(--blue);
    border-color: var(--blue);
    color: #FFFFFF;
    font-weight: 600;
    padding: 7px 16px;
  }
  .btn.primary:hover { background: #2563EB; border-color: #2563EB; }
  .btn.good {
    background: var(--green-soft);
    border-color: rgba(34, 197, 94, 0.4);
    color: #86EFAC;
  }
  .btn.danger {
    background: var(--red-soft);
    border-color: rgba(239, 68, 68, 0.4);
    color: #FCA5A5;
  }
  .btn.sm { padding: 4px 10px; font-size: 0.76rem; }

  .badge {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 0.73rem;
    font-weight: 500;
    border: 1px solid var(--border);
    background: var(--bg-secondary);
    color: var(--text-secondary);
    white-space: nowrap;
  }
  .badge.ok { color: #86EFAC; background: var(--green-soft); border-color: rgba(34, 197, 94, 0.3); }
  .badge.blue { color: #93C5FD; background: var(--blue-soft); border-color: rgba(59, 130, 246, 0.35); }
  .badge.warn { color: #FCD34D; background: var(--amber-soft); border-color: rgba(245, 158, 11, 0.35); }
  .badge.bad { color: #FCA5A5; background: var(--red-soft); border-color: rgba(239, 68, 68, 0.35); }
  .badge.purple { color: #D8B4FE; background: var(--purple-soft); border-color: rgba(168, 85, 247, 0.35); }

  /* Activity Section & Tasks */
  .section-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 12px;
    flex-wrap: wrap;
  }
  .section-title {
    font-size: 0.8rem;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--text-secondary);
  }
  .filter-tabs {
    display: flex;
    gap: 4px;
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 2px;
  }
  .search-input {
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 0.8rem;
    color: var(--text);
    width: 220px;
    max-width: 100%;
  }
  .search-input::placeholder { color: var(--text-muted); }
  .search-input:focus { outline: none; border-color: var(--border-strong); }
  .del-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 8px 10px;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    margin-bottom: 6px;
    flex-wrap: wrap;
  }
  .form-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
    margin-top: 8px;
  }
  .field-input {
    width: 100%;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 7px 10px;
    font-size: 0.82rem;
    color: var(--text);
  }
  .field-input:focus { outline: none; border-color: var(--border-strong); }
  .filter-tab {
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 0.76rem;
    color: var(--text-secondary);
    cursor: pointer;
  }
  .filter-tab.active {
    background: var(--surface);
    color: var(--text);
  }

  .task-list {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .task-card {
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
    transition: border-color 0.15s ease;
  }
  .task-card:hover { border-color: var(--border-strong); }
  .task-card.expanded { background: var(--surface); border-color: var(--border-strong); }

  .task-summary {
    width: 100%;
    text-align: left;
    background: transparent;
    border: none;
    padding: 13px 16px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    cursor: pointer;
  }
  .task-main { min-width: 0; flex: 1; }
  .task-title {
    font-size: 0.92rem;
    font-weight: 500;
    color: var(--text);
    overflow-wrap: anywhere;
  }
  .task-meta {
    margin-top: 3px;
    font-size: 0.78rem;
    color: var(--text-secondary);
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .task-right {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-shrink: 0;
  }
  .chevron {
    color: var(--text-muted);
    font-size: 0.75rem;
    transition: transform 0.15s ease;
  }
  .task-card.expanded .chevron { transform: rotate(180deg); color: var(--text-secondary); }

  .task-details {
    display: none;
    padding: 0 16px 16px;
    border-top: 1px solid var(--border);
    background: var(--bg-secondary);
  }
  .task-card.expanded .task-details { display: block; }

  .detail-block { margin-top: 14px; }
  .detail-label {
    font-size: 0.73rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-muted);
    margin-bottom: 6px;
  }
  .detail-text {
    font-size: 0.84rem;
    color: var(--text);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    max-height: 260px;
    overflow-y: auto;
  }
  .code-pre {
    margin: 0;
    font-family: var(--mono);
    font-size: 0.76rem;
    line-height: 1.5;
    color: var(--text-secondary);
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    max-height: 240px;
    overflow: auto;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .detail-actions {
    margin-top: 14px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
  }
  .detail-btns { display: flex; gap: 8px; flex-wrap: wrap; }
  .task-id-muted { font-family: var(--mono); font-size: 0.72rem; color: var(--text-muted); }

  details.raw-logs > summary {
    cursor: pointer;
    font-size: 0.76rem;
    color: var(--text-secondary);
    user-select: none;
  }
  details.raw-logs > summary:hover { color: var(--text); }

  .empty-state {
    padding: 28px 16px;
    text-align: center;
    border: 1px dashed var(--border);
    border-radius: 10px;
    color: var(--text-muted);
    font-size: 0.84rem;
  }

  /* Settings & Access Modal */
  .modal-backdrop {
    display: none;
    position: fixed;
    inset: 0;
    z-index: 50;
    background: rgba(0, 0, 0, 0.72);
    backdrop-filter: blur(4px);
    align-items: center;
    justify-content: center;
    padding: 20px;
  }
  .modal-backdrop.open { display: flex; }
  .modal {
    width: 100%;
    max-width: 640px;
    max-height: 86vh;
    overflow-y: auto;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 20px;
  }
  .modal-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding-bottom: 12px;
    border-bottom: 1px solid var(--border);
  }
  .modal-title { font-size: 0.95rem; font-weight: 600; color: var(--text); }
  .modal-section { margin-top: 18px; }
  .modal-section h3 {
    margin: 0 0 8px;
    font-size: 0.78rem;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--text-secondary);
  }
  .agent-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 10px 12px;
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: 8px;
    margin-bottom: 8px;
  }
  .info-box {
    background: var(--bg-secondary);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
    font-size: 0.82rem;
    color: var(--text-secondary);
  }
  .mono { font-family: var(--mono); }
  .row-actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }

  /* Toast */
  .toast {
    position: fixed;
    right: 20px;
    bottom: 20px;
    z-index: 60;
    background: var(--surface);
    border: 1px solid var(--border-strong);
    color: var(--text);
    padding: 10px 14px;
    border-radius: 10px;
    font-size: 0.82rem;
    display: none;
    max-width: 340px;
  }
  .toast.show { display: block; }

  @media (max-width: 640px) {
    .topbar-inner { padding: 10px 14px; }
    .workspace { padding: 20px 14px 56px; gap: 20px; }
    .composer textarea { min-height: 92px; padding: 14px 14px 10px; }
    .composer-bar { padding: 10px 12px; }
    .proj-select { max-width: 170px; }
    .task-summary { padding: 12px; }
    .form-grid { grid-template-columns: 1fr; }
    .search-input { width: 100%; }
  }
</style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand-group">
        <span class="brand">EMPEROR</span>
        <span class="divider-v" aria-hidden="true"></span>
        <select id="projSel" class="proj-select" aria-label="Active project"></select>
      </div>
      <div class="nav-right">
        <div id="agentStrip" class="agent-strip" aria-label="Agent availability"></div>
        <button id="helpBtn" class="icon-btn" type="button">How to Use</button>
        <button id="settingsBtn" class="icon-btn" type="button">Settings &amp; Access</button>
      </div>
    </div>
  </header>

  <main class="workspace">
    <section id="attentionZone" class="attention-zone" aria-label="Needs owner attention"></section>

    <section class="composer" aria-label="Command input">
      <textarea
        id="goalPrompt"
        placeholder="Tell Emperor what to inspect, build, or verify — or paste a ChatGPT plan directly..."
      ></textarea>
      <div id="composerHint" class="composer-hint"></div>
      <div class="composer-bar">
        <div class="bar-left">
          <select id="modeSel" class="ctrl-select" aria-label="Execution mode">
            <option value="read_only">Read-only</option>
            <option value="deliverable_dir">Deliverables dir</option>
            <option value="worktree_write">Worktree writes</option>
          </select>
          <div id="agentToggles" class="agent-toggles" role="group" aria-label="Agents">
            <label class="ag-toggle checked" data-agent="codex">
              <input type="checkbox" name="ag" value="codex" checked>
              <span class="dot"></span><span>Codex</span>
            </label>
            <label class="ag-toggle checked" data-agent="antigravity">
              <input type="checkbox" name="ag" value="antigravity" checked>
              <span class="dot"></span><span>Antigravity</span>
            </label>
            <label class="ag-toggle" data-agent="claude">
              <input type="checkbox" name="ag" value="claude">
              <span class="dot"></span><span>Claude</span>
            </label>
          </div>
          <select id="dispatchKind" class="ctrl-select" aria-label="Execution strategy">
            <option value="auto" selected>Auto (Smart)</option>
            <option value="emperor">Workflow (+Review)</option>
            <option value="parallel">Parallel</option>
            <option value="single">Single agent</option>
          </select>
        </div>
        <div class="bar-right">
          <button id="previewPlanBtn" class="btn ghost" type="button" title="Preview capability routing before running">Preview Plan</button>
          <button id="copyBriefBtn" class="btn ghost" type="button" title="Copy project context and prompt template for ChatGPT">Copy Brief</button>
          <button id="runBtn" class="btn primary" type="button">Run</button>
        </div>
      </div>
    </section>

    <section aria-label="Recent tasks">
      <div class="section-head">
        <span class="section-title" id="activityHeading">Activity</span>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <input id="searchInput" class="search-input" type="search" placeholder="Search tasks &amp; deliverables…" aria-label="Search tasks and deliverables">
          <div class="filter-tabs" role="tablist">
            <button class="filter-tab active" data-filter="all" type="button">All</button>
            <button class="filter-tab" data-filter="active" type="button">Active</button>
            <button class="filter-tab" data-filter="unverified" type="button">Needs Check</button>
            <button class="filter-tab" data-filter="attention" type="button">Attention</button>
          </div>
        </div>
      </div>
      <div id="tasksList" class="task-list"></div>
    </section>
  </main>

  <div id="settingsModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="settingsModalTitle">
    <div class="modal">
      <div class="modal-head">
        <span id="settingsModalTitle" class="modal-title">Access, Agents &amp; ChatGPT Integration</span>
        <button id="closeSettingsBtn" class="icon-btn" type="button">Close</button>
      </div>

      <div class="modal-section">
        <h3>Capabilities &amp; Connected Engines</h3>
        <div id="modalAgentsList"></div>
        <div class="row-actions">
          <button id="refreshProbeBtn" class="btn" type="button">Refresh Status</button>
        </div>
      </div>

      <div class="modal-section">
        <h3>Saved Workflows</h3>
        <div id="modalWorkflowsList"></div>
      </div>

      <div class="modal-section">
        <h3>ChatGPT Integration (Honest Local Status)</h3>
        <div class="info-box">
          <div><span class="badge warn">Manual Handoff Ready</span> <span class="badge">MCP Local-Only</span></div>
          <p style="margin: 10px 0 6px;">
            <b>Why direct live link is unavailable:</b> ChatGPT web runs in OpenAI's cloud and cannot reach <span class="mono" id="mcpEndpointLabel"></span> directly without exposing localhost publicly. Custom remote MCP connectors also require a paid Pro/Business/Enterprise plan.
          </p>
          <p style="margin: 0;">
            <b>Lowest-friction workflow:</b> Click <b>Copy Brief for ChatGPT</b>, paste into ChatGPT, then paste ChatGPT's full reply (even with Markdown around the <span class="mono">```json</span> block) directly into the main Emperor command box.
          </p>
        </div>
        <div class="row-actions">
          <button id="modalBriefBtn" class="btn" type="button">Copy Brief for ChatGPT</button>
          <button id="modalRulesBtn" class="btn" type="button">Project AGENTS.md</button>
          <button id="modalRepomixBtn" class="btn" type="button">Repomix Snapshot</button>
        </div>
        <pre id="modalOutputPre" class="code-pre" style="margin-top: 10px; display: none;"></pre>
      </div>

      <div class="modal-section">
        <h3>Workspaces &amp; Projects</h3>
        <details class="raw-logs" id="addWorkspaceDetails">
          <summary>Register a local folder or repository</summary>
          <div class="form-grid" style="margin-top:10px;">
            <input id="newProjName" class="field-input" placeholder="Workspace name (e.g. Research Notes)">
            <select id="newProjMode" class="field-input">
              <option value="read_only">read_only (safe default)</option>
              <option value="deliverable_dir">deliverable_dir (non-Git reports)</option>
              <option value="worktree_write">worktree_write (Git repos only)</option>
            </select>
          </div>
          <input id="newProjPath" class="field-input" style="margin-top:8px;" placeholder="Full local folder path (e.g. C:\Users\...\Notes)">
          <div class="row-actions">
            <button id="addProjectBtn" class="btn" type="button">Register Workspace</button>
            <span id="addProjectMsg" style="font-size:0.79rem;color:var(--text-secondary);align-self:center;"></span>
          </div>
        </details>
      </div>

      <div class="modal-section">
        <h3>Security &amp; Boundaries</h3>
        <div class="info-box">
          Bound strictly to loopback (<span class="mono">127.0.0.1</span>) · Local HttpOnly session cookie auth (tokens are never exposed in UI) · Owner approvals enforced for risky or write gates · BUCKY hardware simulation lock preserved.
        </div>
      </div>
    </div>
  </div>

  <div id="helpModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="helpModalTitle">
    <div class="modal">
      <div class="modal-head">
        <span id="helpModalTitle" class="modal-title">How to Use EMPEROR</span>
        <button id="closeHelpBtn" class="icon-btn" type="button">Close</button>
      </div>
      <div class="modal-section">
        <h3>1. Describe What You Need</h3>
        <div class="info-box">
          Pick a project in the top bar, write your goal in plain English, and press <b>Run</b> (or <span class="mono">Ctrl+Enter</span>). With <b>Auto (Smart)</b> selected, EMPEROR picks the best ready tool or AI agent automatically—or click <b>Preview Plan</b> to review its choice first.
        </div>
      </div>
      <div class="modal-section">
        <h3>2. Execution Modes</h3>
        <div class="info-box">
          <p style="margin:0 0 6px;"><b>Read-only:</b> Inspects files without changing anything.</p>
          <p style="margin:0 0 6px;"><b>Deliverables dir:</b> Reads your folder safely and saves reports, summaries, and charts into an isolated deliverables directory.</p>
          <p style="margin:0;"><b>Worktree writes:</b> For Git repositories only—creates a temporary branch so code changes never touch your main workspace until reviewed.</p>
        </div>
      </div>
      <div class="modal-section">
        <h3>3. Built-in Local Tools vs AI CLIs</h3>
        <div class="info-box">
          <p style="margin:0 0 6px;"><b>Local Files &amp; Data:</b> Always available offline for document summaries, file inventories, CSV/JSON profiling, and SVG charts.</p>
          <p style="margin:0;"><b>Codex, Antigravity &amp; Claude:</b> Used for coding, UI design, and independent cross-reviews when signed in (checked honestly in real time).</p>
        </div>
      </div>
      <div class="modal-section">
        <h3>4. Safety, Approvals &amp; Verification</h3>
        <div class="info-box">
          <p style="margin:0 0 6px;"><b>Needs approval:</b> Risky actions (installs, pushes, secrets, hardware) pause until you click <b>Owner Approve</b> or <b>Deny</b>.</p>
          <p style="margin:0;"><b>Needs check vs Verified:</b> Agent completion alone never marks work <b>Verified</b>. Click <b>Verify / Review</b> for objective lint/test and peer checks.</p>
        </div>
      </div>
    </div>
  </div>

  <div id="toast" class="toast" role="status" aria-live="polite"></div>

<script>
const esc = (s) => String(s ?? '')
  .replace(/&/g, '&amp;')
  .replace(/</g, '&lt;')
  .replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;')
  .replace(/'/g, '&#39;');

const state = {
  agents: [],
  capabilities: [],
  workflows: [],
  tasks: [],
  approvals: [],
  conflicts: [],
  projects: [],
  filter: 'all',
  searchQuery: '',
  expanded: new Set(),
  detailsCache: new Map(),
  diffCache: new Map(),
  deliverablePreview: new Map(),
  initialAgentDefaultsSet: false,
};

let toastTimer = null;
function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 3200);
}

async function copyText(text, successMsg) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      showToast(successMsg);
      return true;
    }
  } catch {}
  showToast('Clipboard unavailable — view output in Settings.');
  return false;
}

const api = async (path, opts = {}) => {
  const res = await fetch(path, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json();
  if (!res.ok && !data.error) {
    data.error = `HTTP ${res.status}`;
  }
  return data;
};

document.getElementById('mcpEndpointLabel').textContent = location.origin + '/mcp';

function relTime(ts) {
  if (!ts) return '';
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - Number(ts)));
  if (diff < 60) return `${diff}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

function parsePlanInput(raw) {
  const txt = (raw || '').trim();
  if (!txt) return null;
  const tryParse = (candidate) => {
    try {
      const val = JSON.parse(candidate);
      if (Array.isArray(val) && val.length && typeof val[0] === 'object') {
        return { tasks_plan: val, goal: '' };
      }
      if (val && typeof val === 'object' && Array.isArray(val.tasks_plan) && val.tasks_plan.length) {
        return { tasks_plan: val.tasks_plan, goal: String(val.goal || '') };
      }
    } catch {}
    return null;
  };
  if (txt.startsWith('[') || txt.startsWith('{')) {
    const direct = tryParse(txt);
    if (direct) return direct;
  }
  const fenced = txt.match(/```(?:json)?\s*([\s\S]*?)```/i);
  if (fenced) {
    const fromFence = tryParse(fenced[1].trim());
    if (fromFence) return fromFence;
  }
  return null;
}

function setComposerHint(msg, kind = '') {
  const el = document.getElementById('composerHint');
  if (!msg) {
    el.className = 'composer-hint';
    el.textContent = '';
    return;
  }
  el.className = `composer-hint visible ${kind}`;
  el.textContent = msg;
}

function statusVisual(status, verificationStatus = '') {
  switch (status) {
    case 'verified':
      return { cls: 'ok', label: 'Verified' };
    case 'completed':
      return verificationStatus === 'verified'
        ? { cls: 'ok', label: 'Verified' }
        : { cls: 'warn', label: 'Needs check' };
    case 'needs_verification':
      return { cls: 'warn', label: 'Needs check' };
    case 'planned':
      return { cls: 'blue', label: 'Planned' };
    case 'running': return { cls: 'blue', label: 'Running' };
    case 'queued': return { cls: 'blue', label: 'Queued' };
    case 'awaiting_approval': return { cls: 'warn', label: 'Needs approval' };
    case 'conflict': return { cls: 'bad', label: 'Conflict' };
    case 'failed': return { cls: 'bad', label: 'Failed' };
    case 'cancelled': return { cls: 'bad', label: 'Cancelled' };
    default: return { cls: '', label: status || 'Unknown' };
  }
}

function syncAgentToggleUI() {
  const map = Object.fromEntries((state.agents || []).map(a => [a.agent, a]));
  document.querySelectorAll('.ag-toggle').forEach(label => {
    const ag = label.dataset.agent;
    const cb = label.querySelector('input');
    const dot = label.querySelector('.dot');
    const info = map[ag];
    if (info && !state.initialAgentDefaultsSet) {
      cb.checked = info.available === 'true';
    }
    label.classList.toggle('checked', cb.checked);
    const ok = info && info.available === 'true';
    const inst = info && info.installed === 'true';
    label.classList.toggle('unauth', Boolean(info && !ok));
    dot.className = 'dot ' + (ok ? 'ok' : (inst ? 'warn' : 'bad'));
    label.title = info ? (info.auth_status || info.version || ag) : ag;
  });
  if ((state.agents || []).length) {
    state.initialAgentDefaultsSet = true;
  }
}

function syncDispatchModeUI() {
  const kind = document.getElementById('dispatchKind').value;
  document.getElementById('agentToggles').style.display = kind === 'auto' ? 'none' : 'inline-flex';
  document.getElementById('modeSel').style.display = kind === 'auto' ? 'none' : 'inline-block';
}

function renderAgentStrip() {
  const activeByAgent = {};
  for (const t of state.tasks) {
    if ((t.status === 'running' || t.status === 'queued') && !activeByAgent[t.agent]) {
      activeByAgent[t.agent] = t.title;
    }
  }
  const topAgents = (state.agents || []).filter(a => ['codex', 'claude', 'antigravity'].includes(a.agent));
  const html = topAgents.map(a => {
    const ok = a.available === 'true';
    const inst = a.installed === 'true';
    const activeTitle = activeByAgent[a.agent];
    const dotCls = activeTitle ? 'blue' : (ok ? 'ok' : (inst ? 'warn' : 'bad'));
    const statusText = activeTitle ? 'Working' : (ok ? 'Ready' : (inst ? 'Auth needed' : 'Offline'));
    const nameLabel = a.agent === 'antigravity' ? 'Antigravity' : (a.agent === 'claude' ? 'Claude' : 'Codex');
    return `<button type="button" class="agent-chip ${activeTitle ? 'working' : ''}" data-open-settings="1" title="${esc((a.auth_status || '') + (activeTitle ? ' · Running: ' + activeTitle : ''))}">
      <span class="dot ${dotCls}"></span>
      <span>${esc(nameLabel)}</span>
      <span style="color:var(--text-muted);">${esc(statusText)}</span>
    </button>`;
  }).join('');
  document.getElementById('agentStrip').innerHTML = html || '<span class="agent-chip"><span class="dot warn"></span>Probing…</span>';

  const caps = (state.capabilities && state.capabilities.length)
    ? state.capabilities
    : (state.agents || []).map(a => ({
        id: a.agent,
        name: a.agent,
        version: a.version,
        auth_status: a.auth_status,
        available: a.available === 'true',
        installed: a.installed === 'true',
        access_tier: 'oauth_account',
        description: '',
      }));

  document.getElementById('modalAgentsList').innerHTML = caps.map(c => {
    const badgeCls = c.available ? 'ok' : (c.installed ? 'warn' : 'bad');
    const badgeLbl = c.available ? 'Ready' : (c.installed ? 'Auth / Offline' : 'Missing');
    const tierLbl = c.access_tier === 'free_local' ? 'Free Local' : 'Account OAuth';
    const activeTitle = activeByAgent[c.id];
    return `<div class="agent-row">
      <div>
        <div style="font-weight:600;">${esc(c.name || c.id)} <span class="mono" style="font-size:0.74rem;color:var(--text-muted);">${esc(c.version || '')}</span></div>
        <div style="font-size:0.78rem;color:var(--text-secondary);">${esc(c.auth_status || 'Unknown')}</div>
        ${c.description ? `<div style="font-size:0.75rem;color:var(--text-muted);margin-top:2px;">${esc(c.description)}</div>` : ''}
        ${activeTitle ? `<div style="font-size:0.77rem;color:var(--blue);margin-top:2px;">Active: ${esc(activeTitle)}</div>` : ''}
      </div>
      <div style="display:flex;flex-direction:column;align-items:flex-end;gap:4px;">
        <span class="badge ${badgeCls}">${badgeLbl}</span>
        <span class="badge">${tierLbl}</span>
      </div>
    </div>`;
  }).join('') || '<div class="info-box">No capabilities probed yet.</div>';

  document.getElementById('modalWorkflowsList').innerHTML = (state.workflows || []).length
    ? state.workflows.map(w => `
      <div class="agent-row">
        <div style="min-width:0;flex:1;">
          <div style="font-weight:600;">${esc(w.name)}</div>
          <div style="font-size:0.77rem;color:var(--text-secondary);overflow-wrap:anywhere;">${esc(w.prompt.slice(0, 110))}${w.prompt.length > 110 ? '…' : ''}</div>
          <div class="mono" style="font-size:0.72rem;color:var(--text-muted);margin-top:2px;">project=${esc(w.project_id)} · mode=${esc(w.mode)}</div>
        </div>
        <div class="detail-btns">
          <button class="btn primary sm" type="button" data-run-wf-id="${esc(w.id)}">Run</button>
          <button class="btn danger sm" type="button" data-del-wf-id="${esc(w.id)}">Delete</button>
        </div>
      </div>
    `).join('')
    : '<div class="info-box">No saved workflows yet. Expand any completed task and click <b>Save Workflow</b> to reuse it anytime.</div>';
}

function renderAttention() {
  const pendingApr = (state.approvals || []).filter(a => a.status === 'pending');
  const openConf = (state.conflicts || []).filter(c => c.status === 'unresolved');
  const zone = document.getElementById('attentionZone');
  if (!pendingApr.length && !openConf.length) {
    zone.className = 'attention-zone';
    zone.innerHTML = '';
    return;
  }
  const aprHtml = pendingApr.map(a => `
    <div class="attention-card">
      <div class="attention-head">
        <div class="attention-title">${esc(a.action_summary)}</div>
        <span class="badge warn">Approval · ${esc(a.category)}</span>
      </div>
      <div class="attention-desc">${esc(a.reason)}</div>
      <div class="detail-btns">
        <button class="btn good sm" type="button" data-approve-id="${esc(a.id)}">Owner Approve</button>
        <button class="btn danger sm" type="button" data-deny-id="${esc(a.id)}">Deny</button>
      </div>
    </div>
  `).join('');

  const confHtml = openConf.map(c => `
    <div class="attention-card conflict">
      <div class="attention-head">
        <div class="attention-title">${esc(c.topic)}</div>
        <span class="badge bad">Conflict — Owner Decision Needed</span>
      </div>
      ${(c.options || []).map((o, idx) => `
        <div style="margin-top:8px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:8px 10px;background:var(--bg-secondary);border:1px solid var(--border);border-radius:8px;">
          <div style="font-size:0.81rem;color:var(--text-secondary);"><b style="color:var(--text);">Option ${idx + 1} (${esc(o.agent || o.file)}):</b> ${esc(o.recommendation)}</div>
          <button class="btn primary sm" type="button" data-conflict-id="${esc(c.id)}" data-choice="${esc(o.recommendation || '')}">Select</button>
        </div>
      `).join('')}
    </div>
  `).join('');

  zone.className = 'attention-zone visible';
  zone.innerHTML = aprHtml + confHtml;
}

function renderTaskDetailsHtml(t) {
  const cached = state.detailsCache.get(t.id);
  const diff = state.diffCache.get(t.id);
  const isActive = t.status === 'running' || t.status === 'queued';

  let body = `<div class="detail-block">
    <div class="detail-label">Objective</div>
    <div class="detail-text">${esc(t.prompt || '(empty)')}</div>
  </div>`;

  if (t.result_summary || t.recommendation || t.error) {
    body += `<div class="detail-block">
      <div class="detail-label">${t.error ? 'Error / Output' : 'Result'}</div>
      <div class="detail-text">${esc(t.error ? t.error + (t.result_summary ? '\n\n' + t.result_summary : '') : t.result_summary)}${t.recommendation ? '\n\nRecommendation: ' + esc(t.recommendation) : ''}</div>
    </div>`;
  }

  if (cached && cached.deliverables && cached.deliverables.length) {
    body += `<div class="detail-block"><div class="detail-label">Deliverables (${cached.deliverables.length})</div>` +
      cached.deliverables.map(d => {
        const preview = state.deliverablePreview.get(d.id);
        const kb = d.size_bytes < 1024 ? `${d.size_bytes} B` : `${(d.size_bytes / 1024).toFixed(1)} KB`;
        return `<div class="del-row">
          <div>
            <div style="font-size:0.83rem;font-weight:500;color:var(--text);">${esc(d.title)}</div>
            <div class="mono" style="font-size:0.73rem;color:var(--text-muted);">${esc(d.relative_path)} · ${esc(d.kind)} · ${kb}</div>
          </div>
          <div class="detail-btns">
            <button class="btn sm" type="button" data-preview-del-id="${esc(d.id)}" data-task-id="${esc(t.id)}">${preview !== undefined ? 'Hide' : 'Preview'}</button>
            <a class="btn sm" style="text-decoration:none;" href="/api/deliverables/${encodeURIComponent(d.id)}/content?download=1">Download</a>
          </div>
        </div>` + (preview !== undefined ? `<pre class="code-pre" style="margin-bottom:8px;">${esc(preview)}</pre>` : '');
      }).join('') + `</div>`;
  }

  if (cached && cached.reviews && cached.reviews.length) {
    body += `<div class="detail-block"><div class="detail-label">Independent Review</div>` +
      cached.reviews.map(r => {
        const vCls = r.verdict === 'PASS' ? 'ok' : (r.verdict === 'WARN' ? 'warn' : 'bad');
        const lintLbl = r.lint_passed === 1 ? 'Lint: pass' : (r.lint_passed === 0 ? 'Lint: fail' : 'Lint: skipped');
        const testLbl = r.test_passed === 1 ? 'Tests: pass' : (r.test_passed === 0 ? 'Tests: fail' : 'Tests: skipped');
        return `<div class="info-box" style="margin-bottom:6px;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <span class="badge ${vCls}">${esc(r.verdict)}</span>
            <span class="badge">${esc(r.reviewer_agent)}</span>
            <span class="badge">${lintLbl}</span>
            <span class="badge">${testLbl}</span>
          </div>
          <div style="white-space:pre-wrap;color:var(--text);">${esc(r.summary)}</div>
        </div>`;
      }).join('') + `</div>`;
  }

  if (t.worktree_path) {
    if (diff) {
      const files = (diff.changed_files || []).join(', ') || '(clean)';
      body += `<div class="detail-block">
        <div class="detail-label">Code Changes (${esc(t.branch_name || 'worktree')})</div>
        <div class="info-box" style="margin-bottom:6px;">Changed: ${esc(files)} · AGENTS.md protected: ${diff.agents_md_modified ? 'MODIFIED!' : 'intact'}</div>
        ${diff.diff_excerpt ? `<pre class="code-pre">${esc(diff.diff_excerpt)}</pre>` : ''}
      </div>`;
    } else {
      body += `<div class="detail-block"><div class="detail-label">Code Changes</div><div class="info-box">Loading worktree diff…</div></div>`;
    }
  }

  if (cached && cached.logs && cached.logs.length) {
    const logTxt = cached.logs.map(l => `[${l.level}] ${l.message}`).join('\n');
    body += `<div class="detail-block">
      <details class="raw-logs">
        <summary>Execution Logs (${cached.logs.length})</summary>
        <pre class="code-pre" style="margin-top:6px;">${esc(logTxt)}</pre>
      </details>
    </div>`;
  } else if (!cached) {
    body += `<div class="detail-block"><div class="info-box">Loading details…</div></div>`;
  }

  const canRetry = !isActive && t.status !== 'awaiting_approval' && t.status !== 'planned' && t.agent !== 'commander';
  body += `<div class="detail-actions">
    <div class="detail-btns">
      ${isActive ? `<button class="btn danger sm" type="button" data-cancel-id="${esc(t.id)}">Cancel</button>` : ''}
      ${t.status === 'planned' ? `<button class="btn primary sm" type="button" data-exec-planned-id="${esc(t.id)}">Execute Planned</button>` : ''}
      ${t.agent !== 'commander' && (t.status === 'completed' || t.status === 'needs_verification' || t.status === 'verified') ? `<button class="btn sm" type="button" data-review-id="${esc(t.id)}">Verify / Review</button>` : ''}
      ${canRetry ? `<button class="btn sm" type="button" data-retry-id="${esc(t.id)}">Retry</button>` : ''}
      ${t.agent !== 'commander' ? `<button class="btn sm" type="button" data-save-wf-id="${esc(t.id)}">Save Workflow</button>` : ''}
      ${t.worktree_path ? `<button class="btn danger sm" type="button" data-clean-wt-id="${esc(t.id)}">Remove Worktree</button>` : ''}
      <button class="btn sm" type="button" data-copy-result-id="${esc(t.id)}">Copy Result</button>
    </div>
    <span class="task-id-muted">${esc(t.id)}${t.retried_from ? ' · retry of ' + esc(t.retried_from) : ''}</span>
  </div>`;
  return body;
}

function renderTasks() {
  const filtered = (state.tasks || []).filter(t => {
    if (state.filter === 'active') return t.status === 'running' || t.status === 'queued' || t.status === 'planned';
    if (state.filter === 'unverified') return t.status === 'needs_verification' || (t.status === 'completed' && t.verification_status !== 'verified');
    if (state.filter === 'attention') return t.status === 'awaiting_approval' || t.status === 'conflict' || t.status === 'failed';
    return true;
  });

  document.getElementById('activityHeading').textContent = `Activity (${filtered.length})`;
  const listEl = document.getElementById('tasksList');
  if (!filtered.length) {
    listEl.innerHTML = `<div class="empty-state">${state.searchQuery ? 'No tasks match your search.' : (state.filter === 'all' ? 'No tasks yet. Enter an instruction above to begin.' : 'No tasks match this filter.')}</div>`;
    return;
  }

  listEl.innerHTML = filtered.map(t => {
    const vis = statusVisual(t.status, t.verification_status);
    const expanded = state.expanded.has(t.id);
    const agentLbl = t.agent === 'commander' ? 'Emperor' : t.agent;
    const modeLbl = t.mode === 'worktree_write' ? 'Worktree' : (t.mode === 'deliverable_dir' ? 'Deliverables' : 'Read-only');
    const progressHint = t.status === 'running' ? 'Working…' : (t.recommendation ? 'Has recommendation' : '');
    return `<div class="task-card ${expanded ? 'expanded' : ''}" data-task-card="${esc(t.id)}">
      <button class="task-summary" type="button" data-toggle-task="${esc(t.id)}" aria-expanded="${expanded ? 'true' : 'false'}">
        <div class="task-main">
          <div class="task-title">${esc(t.title)}</div>
          <div class="task-meta">
            <span>${esc(agentLbl)}</span>
            <span>·</span>
            <span>${esc(modeLbl)}</span>
            ${t.created_at ? `<span>·</span><span>${esc(relTime(t.created_at))}</span>` : ''}
            ${progressHint ? `<span>·</span><span>${esc(progressHint)}</span>` : ''}
          </div>
        </div>
        <div class="task-right">
          <span class="badge ${vis.cls}">${esc(vis.label)}</span>
          <span class="chevron">▾</span>
        </div>
      </button>
      <div class="task-details">${expanded ? renderTaskDetailsHtml(t) : ''}</div>
    </div>`;
  }).join('');
}

async function fetchExpandedData(id) {
  const [detail, diff] = await Promise.all([
    api('/api/tasks/' + encodeURIComponent(id)),
    (() => {
      const t = state.tasks.find(x => x.id === id);
      return t && t.worktree_path ? api('/api/tasks/' + encodeURIComponent(id) + '/diff') : Promise.resolve(null);
    })(),
  ]);
  if (detail && detail.task) state.detailsCache.set(id, detail);
  if (diff && !diff.error) state.diffCache.set(id, diff);
  renderTasks();
}

async function loadAll() {
  const healthPromise = Promise.all([api('/api/health'), api('/api/capabilities')]).then(([health, capRes]) => {
    if (health && Array.isArray(health.agents)) {
      state.agents = health.agents;
    }
    if (capRes && Array.isArray(capRes.capabilities)) {
      state.capabilities = capRes.capabilities;
    }
    syncAgentToggleUI();
    renderAgentStrip();
  });

  const qParam = state.searchQuery ? `&q=${encodeURIComponent(state.searchQuery)}` : '';
  const [projects, tasks, approvals, conflicts, workflows] = await Promise.all([
    api('/api/projects'),
    api('/api/tasks?limit=40' + qParam),
    api('/api/approvals'),
    api('/api/conflicts'),
    api('/api/workflows'),
  ]);

  state.projects = projects.projects || [];
  state.tasks = tasks.tasks || [];
  state.approvals = approvals.approvals || [];
  state.conflicts = conflicts.conflicts || [];
  state.workflows = workflows.workflows || [];

  const projSel = document.getElementById('projSel');
  const prev = projSel.value;
  projSel.innerHTML = state.projects.map(p =>
    `<option value="${esc(p.id)}">${esc(p.name)}</option>`
  ).join('');
  if (prev && state.projects.some(p => p.id === prev)) projSel.value = prev;

  renderAttention();
  renderTasks();
  await healthPromise;

  for (const tid of state.expanded) {
    const t = state.tasks.find(x => x.id === tid);
    if (t && (t.status === 'running' || t.status === 'queued' || !state.detailsCache.has(tid))) {
      fetchExpandedData(tid);
    }
  }
}

function selectedAgents() {
  return [...document.querySelectorAll('input[name="ag"]:checked')].map(el => el.value);
}

async function dispatchCommand(previewOnly = false) {
  const project_id = document.getElementById('projSel').value;
  const raw = document.getElementById('goalPrompt').value.trim();
  const mode = document.getElementById('modeSel').value;
  const kind = document.getElementById('dispatchKind').value;
  const agents = selectedAgents();
  if (!raw) {
    setComposerHint('Enter an instruction or paste a ChatGPT plan first.', 'err');
    return;
  }

  const parsedPlan = parsePlanInput(raw);
  let res;
  setComposerHint(previewOnly ? 'Building plan…' : 'Dispatching…', 'blue');

  if (previewOnly) {
    res = await api('/api/auto', {
      method: 'POST',
      body: JSON.stringify({ project_id, goal: raw, preview_only: true, wait: false }),
    });
  } else if (parsedPlan || kind === 'emperor') {
    const goal = parsedPlan ? (parsedPlan.goal || 'Execute ChatGPT Commander Plan') : raw;
    res = await api('/api/emperor/run', {
      method: 'POST',
      body: JSON.stringify({
        project_id,
        goal,
        mode,
        agents: parsedPlan ? null : (agents.length ? agents : null),
        tasks_plan: parsedPlan ? parsedPlan.tasks_plan : null,
        wait: false,
      }),
    });
  } else if (kind === 'auto') {
    res = await api('/api/auto', {
      method: 'POST',
      body: JSON.stringify({ project_id, goal: raw, preview_only: false, wait: false }),
    });
  } else if (kind === 'parallel') {
    if (!agents.length) {
      setComposerHint('Select at least one agent.', 'err');
      return;
    }
    res = await api('/api/delegate', {
      method: 'POST',
      body: JSON.stringify({ project_id, goal: raw, agents, mode, wait: false }),
    });
  } else {
    if (!agents.length) {
      setComposerHint('Select at least one agent.', 'err');
      return;
    }
    res = await api('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({
        project_id,
        title: raw.split('\n')[0].slice(0, 72) || 'Task',
        prompt: raw,
        agent: agents[0],
        mode,
        wait: false,
      }),
    });
  }

  if (res.error) {
    setComposerHint(res.error, 'err');
    return;
  }
  const createdId = (res.parent_task && res.parent_task.id) || (res.task && res.task.id) || res.id || '';
  if (createdId) state.expanded.add(createdId);
  document.getElementById('goalPrompt').value = '';
  const msg = previewOnly && res.plan
    ? `Planned (${res.plan.category}): ${res.plan.agents.join(', ')} in ${res.plan.mode}. Review below.`
    : (res.plan ? `Auto-routed (${res.plan.category} -> ${res.plan.agents.join(', ')}).` : 'Task started cleanly.');
  setComposerHint(msg, previewOnly ? 'blue' : 'ok');
  if (!previewOnly) setTimeout(() => setComposerHint(''), 3200);
  await loadAll();
  if (createdId) fetchExpandedData(createdId);
}

async function generateEmperorBrief(showInModal = false) {
  const project_id = document.getElementById('projSel').value;
  const goal = document.getElementById('goalPrompt').value.trim();
  const res = await api('/api/emperor/brief', {
    method: 'POST',
    body: JSON.stringify({ project_id, goal }),
  });
  const txt = res.brief_text || JSON.stringify(res, null, 2);
  if (showInModal) {
    const pre = document.getElementById('modalOutputPre');
    pre.style.display = 'block';
    pre.textContent = txt;
  }
  await copyText(txt, 'Brief copied — paste into ChatGPT.');
}

// Event Wiring
document.getElementById('goalPrompt').addEventListener('input', (e) => {
  const plan = parsePlanInput(e.target.value);
  if (plan) {
    setComposerHint(`Detected ChatGPT plan (${plan.tasks_plan.length} task${plan.tasks_plan.length === 1 ? '' : 's'}) — click Run to execute.`, 'blue');
  } else {
    setComposerHint('');
  }
});

document.getElementById('goalPrompt').addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
    e.preventDefault();
    dispatchCommand(false);
  }
});

document.getElementById('dispatchKind').addEventListener('change', syncDispatchModeUI);
document.getElementById('runBtn').addEventListener('click', () => dispatchCommand(false));
document.getElementById('previewPlanBtn').addEventListener('click', () => dispatchCommand(true));
document.getElementById('copyBriefBtn').addEventListener('click', () => generateEmperorBrief(false));

document.getElementById('agentToggles').addEventListener('change', (e) => {
  if (e.target && e.target.name === 'ag') {
    syncAgentToggleUI();
  }
});

document.querySelectorAll('.filter-tab').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.filter-tab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    state.filter = btn.dataset.filter;
    renderTasks();
  });
});

document.getElementById('agentStrip').addEventListener('click', (e) => {
  if (e.target.closest('[data-open-settings]')) {
    document.getElementById('settingsModal').classList.add('open');
  }
});
document.getElementById('settingsBtn').addEventListener('click', () => {
  document.getElementById('settingsModal').classList.add('open');
});
document.getElementById('closeSettingsBtn').addEventListener('click', () => {
  document.getElementById('settingsModal').classList.remove('open');
});
document.getElementById('settingsModal').addEventListener('click', (e) => {
  if (e.target.id === 'settingsModal') {
    document.getElementById('settingsModal').classList.remove('open');
  }
});
document.getElementById('helpBtn').addEventListener('click', () => {
  document.getElementById('helpModal').classList.add('open');
});
document.getElementById('closeHelpBtn').addEventListener('click', () => {
  document.getElementById('helpModal').classList.remove('open');
});
document.getElementById('helpModal').addEventListener('click', (e) => {
  if (e.target.id === 'helpModal') {
    document.getElementById('helpModal').classList.remove('open');
  }
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    document.getElementById('settingsModal').classList.remove('open');
    document.getElementById('helpModal').classList.remove('open');
  }
});

document.getElementById('refreshProbeBtn').addEventListener('click', async () => {
  showToast('Refreshing agent probes…');
  await api('/api/agents/probe');
  state.initialAgentDefaultsSet = false;
  await loadAll();
  showToast('Agent status updated.');
});

document.getElementById('modalBriefBtn').addEventListener('click', () => generateEmperorBrief(true));

document.getElementById('modalRulesBtn').addEventListener('click', async () => {
  const pid = document.getElementById('projSel').value;
  const res = await api(`/api/projects/${encodeURIComponent(pid)}/context`);
  const pre = document.getElementById('modalOutputPre');
  pre.style.display = 'block';
  pre.textContent = res.agents_md || '(no AGENTS.md found)';
});

document.getElementById('modalRepomixBtn').addEventListener('click', async () => {
  const pid = document.getElementById('projSel').value;
  showToast('Generating Repomix snapshot…');
  const res = await api(`/api/projects/${encodeURIComponent(pid)}/repomix`, { method: 'POST', body: '{}' });
  const pre = document.getElementById('modalOutputPre');
  pre.style.display = 'block';
  pre.textContent = JSON.stringify(res, null, 2);
});

let searchTimer = null;
document.getElementById('searchInput').addEventListener('input', (e) => {
  state.searchQuery = e.target.value.trim();
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadAll(), 180);
});

document.getElementById('addProjectBtn').addEventListener('click', async () => {
  const name = document.getElementById('newProjName').value.trim();
  const path = document.getElementById('newProjPath').value.trim();
  const default_mode = document.getElementById('newProjMode').value;
  const msgEl = document.getElementById('addProjectMsg');
  if (!name || !path) {
    msgEl.textContent = 'Name and folder path are required.';
    return;
  }
  const id = name.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-|-$/g, '') || 'workspace';
  const res = await api('/api/projects', {
    method: 'POST',
    body: JSON.stringify({ id, name, path, default_mode }),
  });
  if (res.error) {
    msgEl.textContent = res.error;
    return;
  }
  document.getElementById('newProjName').value = '';
  document.getElementById('newProjPath').value = '';
  msgEl.textContent = `Registered '${res.project.name}' (${res.project.kind}).`;
  await loadAll();
  document.getElementById('projSel').value = res.project.id;
  showToast(`Workspace '${res.project.name}' ready.`);
});

document.getElementById('modalWorkflowsList').addEventListener('click', async (e) => {
  const runBtn = e.target.closest('[data-run-wf-id]');
  if (runBtn) {
    const res = await api(`/api/workflows/${encodeURIComponent(runBtn.dataset.runWfId)}/run`, {
      method: 'POST',
      body: '{}',
    });
    document.getElementById('settingsModal').classList.remove('open');
    const createdId = (res.parent_task && res.parent_task.id) || res.id || '';
    if (createdId) state.expanded.add(createdId);
    showToast('Saved workflow started.');
    await loadAll();
    if (createdId) fetchExpandedData(createdId);
    return;
  }
  const delBtn = e.target.closest('[data-del-wf-id]');
  if (delBtn) {
    await api(`/api/workflows/${encodeURIComponent(delBtn.dataset.delWfId)}`, { method: 'DELETE' });
    showToast('Workflow deleted.');
    await loadAll();
  }
});

document.getElementById('attentionZone').addEventListener('click', async (e) => {
  const aprBtn = e.target.closest('[data-approve-id]');
  if (aprBtn) {
    await api(`/api/approvals/${encodeURIComponent(aprBtn.dataset.approveId)}/decide`, {
      method: 'POST',
      body: JSON.stringify({ approved: true, run_async: true }),
    });
    showToast('Approved — queued for execution.');
    await loadAll();
    return;
  }
  const denyBtn = e.target.closest('[data-deny-id]');
  if (denyBtn) {
    await api(`/api/approvals/${encodeURIComponent(denyBtn.dataset.denyId)}/decide`, {
      method: 'POST',
      body: JSON.stringify({ approved: false, run_async: false }),
    });
    showToast('Request denied.');
    await loadAll();
    return;
  }
  const confBtn = e.target.closest('[data-conflict-id]');
  if (confBtn) {
    await api(`/api/conflicts/${encodeURIComponent(confBtn.dataset.conflictId)}/resolve`, {
      method: 'POST',
      body: JSON.stringify({ owner_choice: confBtn.dataset.choice }),
    });
    showToast('Conflict resolved by Owner.');
    await loadAll();
  }
});

document.getElementById('tasksList').addEventListener('click', async (e) => {
  const toggleBtn = e.target.closest('[data-toggle-task]');
  if (toggleBtn) {
    const id = toggleBtn.dataset.toggleTask;
    if (state.expanded.has(id)) {
      state.expanded.delete(id);
      renderTasks();
    } else {
      state.expanded.add(id);
      renderTasks();
      fetchExpandedData(id);
    }
    return;
  }

  const cancelBtn = e.target.closest('[data-cancel-id]');
  if (cancelBtn) {
    await api(`/api/tasks/${encodeURIComponent(cancelBtn.dataset.cancelId)}/cancel`, { method: 'POST', body: '{}' });
    showToast('Cancellation requested.');
    await loadAll();
    return;
  }

  const revBtn = e.target.closest('[data-review-id]');
  if (revBtn) {
    const id = revBtn.dataset.reviewId;
    showToast('Running independent review…');
    await api(`/api/tasks/${encodeURIComponent(id)}/review`, { method: 'POST', body: '{}' });
    await fetchExpandedData(id);
    await loadAll();
    return;
  }

  const cleanBtn = e.target.closest('[data-clean-wt-id]');
  if (cleanBtn) {
    const id = cleanBtn.dataset.cleanWtId;
    const res = await api(`/api/tasks/${encodeURIComponent(id)}/cleanup_worktree`, { method: 'POST', body: '{}' });
    showToast(res.removed ? 'Worktree removed.' : (res.error || 'No worktree removed.'));
    state.diffCache.delete(id);
    await loadAll();
    return;
  }

  const retryBtn = e.target.closest('[data-retry-id]');
  if (retryBtn) {
    const id = retryBtn.dataset.retryId;
    const res = await api(`/api/tasks/${encodeURIComponent(id)}/retry`, { method: 'POST', body: '{}' });
    if (res.error) {
      showToast(res.error);
      return;
    }
    if (res.id) state.expanded.add(res.id);
    showToast(`Retried task as ${res.id || 'new task'}.`);
    await loadAll();
    if (res.id) fetchExpandedData(res.id);
    return;
  }

  const execPlanBtn = e.target.closest('[data-exec-planned-id]');
  if (execPlanBtn) {
    const id = execPlanBtn.dataset.execPlannedId;
    await api(`/api/tasks/${encodeURIComponent(id)}/execute`, { method: 'POST', body: '{}' });
    showToast('Planned task started.');
    await loadAll();
    return;
  }

  const prevDelBtn = e.target.closest('[data-preview-del-id]');
  if (prevDelBtn) {
    const delId = prevDelBtn.dataset.previewDelId;
    if (state.deliverablePreview.has(delId)) {
      state.deliverablePreview.delete(delId);
      renderTasks();
    } else {
      const data = await api(`/api/deliverables/${encodeURIComponent(delId)}/content`);
      state.deliverablePreview.set(delId, data.error ? data.error : (data.content || '(empty)'));
      renderTasks();
    }
    return;
  }

  const saveWfBtn = e.target.closest('[data-save-wf-id]');
  if (saveWfBtn) {
    const id = saveWfBtn.dataset.saveWfId;
    const t = state.tasks.find(x => x.id === id);
    if (!t) return;
    const res = await api('/api/workflows', {
      method: 'POST',
      body: JSON.stringify({
        name: t.title.slice(0, 60),
        project_id: t.project_id,
        prompt: t.prompt,
        mode: t.mode,
        agent: t.agent === 'commander' ? '' : t.agent,
      }),
    });
    showToast(res.error ? res.error : 'Saved workflow to Settings.');
    await loadAll();
    return;
  }

  const copyBtn = e.target.closest('[data-copy-result-id]');
  if (copyBtn) {
    const id = copyBtn.dataset.copyResultId;
    const t = state.tasks.find(x => x.id === id);
    const det = state.detailsCache.get(id);
    if (!t) return;
    const revTxt = det && det.reviews && det.reviews.length
      ? '\nReviews:\n' + det.reviews.map(r => `- ${r.reviewer_agent}: ${r.verdict} (${r.summary})`).join('\n')
      : '';
    const summary = `[${t.title}] status=${t.status} agent=${t.agent}\n${t.result_summary || t.error || ''}${revTxt}`.trim();
    await copyText(summary, 'Task result copied for ChatGPT.');
  }
});

syncDispatchModeUI();
loadAll();
setInterval(loadAll, 4000);
</script>
</body>
</html>
"""


class CommandCentreWebApp:
    """Binds orchestrator, MCP handler, OAuth 2.1 flow, and local browser session state."""

    def __init__(
        self,
        orchestrator: CommandCentreOrchestrator,
        token_manager: Optional[TokenManager] = None,
    ):
        self.orchestrator = orchestrator
        self.tokens = (
            token_manager
            if token_manager is not None
            else TokenManager(orchestrator.config.token_path)
        )
        self.mcp = CommandCentreMCPHandler(orchestrator)
        self._local_cookie = secrets.token_urlsafe(24)
        self._oauth_lock = threading.RLock()
        self._auth_codes: Dict[str, Dict[str, Any]] = {}
        self._oauth_tokens: Dict[str, float] = {}
        self._cached_probe: Optional[list] = None

    def _is_loopback_host(self, host_header: Optional[str]) -> bool:
        if not host_header:
            return False
        host_only = host_header.split(":", 1)[0].lower().strip("[]")
        return host_only in ("127.0.0.1", "localhost", "::1")

    def is_authorized(
        self,
        headers: Any,
        allow_local_cookie: bool = True,
    ) -> bool:
        auth_hdr = headers.get("Authorization")
        if self.tokens.verify_bearer(auth_hdr):
            return True
        if auth_hdr and auth_hdr.startswith("Bearer "):
            cand = auth_hdr[7:].strip()
            with self._oauth_lock:
                exp = self._oauth_tokens.get(cand)
                if exp and exp > time.time():
                    return True

        if allow_local_cookie and self._is_loopback_host(headers.get("Host")):
            origin = headers.get("Origin")
            if origin:
                parsed = urlparse(origin)
                if not self._is_loopback_host(parsed.netloc):
                    return False
            cookie_hdr = headers.get("Cookie")
            if cookie_hdr:
                jar = SimpleCookie()
                jar.load(cookie_hdr)
                morsel = jar.get("cc_local_session")
                if morsel and morsel.value == self._local_cookie:
                    return True
        return False

    def create_auth_code(self, client_id: str, redirect_uri: str, code_challenge: str) -> str:
        if not code_challenge or len(code_challenge) < 32:
            raise ValueError("PKCE S256 code_challenge is required.")
        code = secrets.token_urlsafe(24)
        with self._oauth_lock:
            self._auth_codes[code] = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": code_challenge,
                "exp": time.time() + 300,
            }
        return code

    def exchange_auth_code(
        self, code: str, client_id: str, redirect_uri: str, code_verifier: str
    ) -> Optional[str]:
        with self._oauth_lock:
            rec = self._auth_codes.pop(code, None)
            if not rec or rec["exp"] < time.time():
                return None
            if rec["client_id"] != client_id or rec["redirect_uri"] != redirect_uri:
                return None
            if not rec["code_challenge"] or not code_verifier:
                return None
            digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
            expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            if expected != rec["code_challenge"]:
                return None
            access_token = secrets.token_urlsafe(32)
            self._oauth_tokens[access_token] = time.time() + 86400
            return access_token


def make_http_handler(app: CommandCentreWebApp):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, data: Any, extra_headers: Optional[Dict[str, str]] = None) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Frame-Options", "DENY")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, status: int, body: str, extra_headers: Optional[Dict[str, str]] = None) -> None:
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Frame-Options", "DENY")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 2_000_000:
                return b""
            return self.rfile.read(length)

        def _read_json(self) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
            raw = self._read_body()
            if not raw:
                return {}, None
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    return None, "Request body must be a JSON object."
                return parsed, None
            except Exception as exc:
                return None, f"Malformed JSON: {exc}"

        def _base_url(self) -> str:
            proto = self.headers.get("X-Forwarded-Proto") or "http"
            host = self.headers.get("Host") or f"127.0.0.1:{app.orchestrator.config.port}"
            return f"{proto}://{host}"

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" and app._is_loopback_host(self.headers.get("Host")):
                cookie = f"cc_local_session={app._local_cookie}; HttpOnly; SameSite=Strict; Path=/"
                self._send_html(HTTPStatus.OK, _DASHBOARD_HTML, {"Set-Cookie": cookie})
                return

            if path == "/.well-known/oauth-authorization-server":
                base = self._base_url()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "issuer": base,
                        "authorization_endpoint": f"{base}/oauth/authorize",
                        "token_endpoint": f"{base}/oauth/token",
                        "registration_endpoint": f"{base}/oauth/register",
                        "response_types_supported": ["code"],
                        "grant_types_supported": ["authorization_code"],
                        "code_challenge_methods_supported": ["S256"],
                        "token_endpoint_auth_methods_supported": ["none"],
                    },
                )
                return

            if path == "/.well-known/oauth-protected-resource":
                base = self._base_url()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "resource": f"{base}/mcp",
                        "authorization_servers": [base],
                    },
                )
                return

            if path == "/oauth/authorize":
                qs = parse_qs(parsed.query)
                raw_cid = (qs.get("client_id") or [""])[0]
                raw_ruri = (qs.get("redirect_uri") or [""])[0]
                raw_ch = (qs.get("code_challenge") or [""])[0]
                raw_method = (qs.get("code_challenge_method") or ["S256"])[0]
                client = app.orchestrator.store.get_oauth_client(raw_cid)
                if not client or raw_ruri not in client["redirect_uris"]:
                    self._send_html(HTTPStatus.BAD_REQUEST, "Unknown OAuth client_id or unregistered redirect_uri.")
                    return
                if raw_method != "S256" or len(raw_ch) < 32:
                    self._send_html(HTTPStatus.BAD_REQUEST, "PKCE S256 code_challenge is required.")
                    return
                cid = html.escape(raw_cid)
                ruri = html.escape(raw_ruri)
                state = html.escape((qs.get("state") or [""])[0])
                ch = html.escape(raw_ch)
                form = (
                    "<html><body style='background:#080808;color:#F2F2F2;font-family:system-ui;padding:36px;max-width:520px;margin:0 auto;'>"
                    "<h2 style='font-size:1rem;letter-spacing:0.12em;'>EMPEROR — AUTHORIZE CONNECTOR</h2>"
                    f"<p style='color:#999999;'>Client: <b style='color:#F2F2F2;'>{html.escape(client['client_name'])}</b></p>"
                    "<p style='color:#999999;'>Enter your local Command Centre token (from data/auth_token.txt) to authorize access:</p>"
                    "<form method='POST' action='/oauth/authorize'>"
                    f"<input type='hidden' name='client_id' value='{cid}'>"
                    f"<input type='hidden' name='redirect_uri' value='{ruri}'>"
                    f"<input type='hidden' name='state' value='{state}'>"
                    f"<input type='hidden' name='code_challenge' value='{ch}'>"
                    "<input type='password' name='owner_token' placeholder='Command Centre token' style='padding:10px;width:100%;background:#171717;color:#F2F2F2;border:1px solid #292929;border-radius:8px;'><br><br>"
                    "<button type='submit' style='padding:9px 18px;background:#3B82F6;color:#fff;border:none;border-radius:8px;font-weight:600;cursor:pointer;'>Approve Connector</button>"
                    "</form></body></html>"
                )
                self._send_html(HTTPStatus.OK, form)
                return

            if not app.is_authorized(self.headers, allow_local_cookie=True):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
                return

            if path == "/api/health":
                if app._cached_probe is None:
                    app._cached_probe = app.orchestrator.probe_agents()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "auth_mode": "local_session_cookie",
                        "agents": app._cached_probe,
                    },
                )
                return

            if path == "/api/agents/probe":
                app._cached_probe = app.orchestrator.probe_agents()
                self._send_json(HTTPStatus.OK, {"agents": app._cached_probe})
                return

            if path == "/api/capabilities":
                self._send_json(
                    HTTPStatus.OK, {"capabilities": app.orchestrator.list_capabilities()}
                )
                return

            if path == "/api/workflows":
                self._send_json(
                    HTTPStatus.OK, {"workflows": app.orchestrator.store.list_workflows()}
                )
                return

            if path == "/api/projects":
                self._send_json(HTTPStatus.OK, {"projects": app.orchestrator.store.list_projects()})
                return

            m_ctx = re.fullmatch(r"/api/projects/([a-zA-Z0-9_-]+)/context", path)
            if m_ctx:
                try:
                    self._send_json(HTTPStatus.OK, app.orchestrator.get_project_context(m_ctx.group(1)))
                except ValueError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return

            if path == "/api/tasks":
                qs = parse_qs(parsed.query)
                try:
                    limit = int((qs.get("limit") or ["50"])[0])
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "limit must be an integer"})
                    return
                status = (qs.get("status") or [None])[0]
                project_id = (qs.get("project_id") or [None])[0]
                q = (qs.get("q") or [None])[0]
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "tasks": app.orchestrator.store.list_tasks(
                            limit=limit, status=status, project_id=project_id, query=q
                        )
                    },
                )
                return

            m_diff = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/diff", path)
            if m_diff:
                try:
                    self._send_json(HTTPStatus.OK, app.orchestrator.get_task_diff(m_diff.group(1)))
                except ValueError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return

            m_del_list = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/deliverables", path)
            if m_del_list:
                tid = m_del_list.group(1)
                if not app.orchestrator.store.get_task(tid):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown task '{tid}'."})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {"task_id": tid, "deliverables": app.orchestrator.store.list_deliverables(tid)},
                )
                return

            m_del_content = re.fullmatch(r"/api/deliverables/([a-zA-Z0-9_-]+)/content", path)
            if m_del_content:
                qs = parse_qs(parsed.query)
                download = (qs.get("download") or ["0"])[0] == "1"
                try:
                    res = app.orchestrator.read_deliverable_content(m_del_content.group(1))
                except ValueError as exc:
                    status_code = HTTPStatus.FORBIDDEN if "escapes" in str(exc).lower() or "blocked" in str(exc).lower() else HTTPStatus.NOT_FOUND
                    self._send_json(status_code, {"error": str(exc)})
                    return
                if download:
                    raw_bytes = res["raw_bytes"]
                    fname = Path(res["deliverable"]["relative_path"]).name.replace('"', "")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("X-Frame-Options", "DENY")
                    self.send_header("Content-Length", str(len(raw_bytes)))
                    self.end_headers()
                    self.wfile.write(raw_bytes)
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "deliverable": res["deliverable"],
                        "content": res["content"],
                        "truncated": res["truncated"],
                    },
                )
                return

            m_task = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)", path)
            if m_task:
                tid = m_task.group(1)
                task = app.orchestrator.store.get_task(tid)
                if not task:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown task '{tid}'."})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "task": task,
                        "logs": app.orchestrator.store.get_logs(tid),
                        "reviews": app.orchestrator.store.list_reviews(tid),
                        "deliverables": app.orchestrator.store.list_deliverables(tid),
                    },
                )
                return

            if path == "/api/approvals":
                self._send_json(HTTPStatus.OK, {"approvals": app.orchestrator.store.list_approvals()})
                return

            if path == "/api/conflicts":
                self._send_json(HTTPStatus.OK, {"conflicts": app.orchestrator.store.list_conflicts()})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/oauth/register":
                body, err = self._read_json()
                if err or body is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": err})
                    return
                redirects = body.get("redirect_uris")
                if not isinstance(redirects, list) or not redirects:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Non-empty redirect_uris list is required"})
                    return
                clean_uris = [str(u).strip() for u in redirects]
                if not all(is_valid_oauth_redirect_uri(u) for u in clean_uris):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "All redirect_uris must be valid https:// or loopback http:// URLs"},
                    )
                    return
                cid = "cc-" + secrets.token_hex(8)
                app.orchestrator.store.register_oauth_client(
                    cid, str(body.get("client_name") or "mcp-client"), clean_uris
                )
                self._send_json(
                    HTTPStatus.CREATED,
                    {
                        "client_id": cid,
                        "client_name": body.get("client_name") or "mcp-client",
                        "redirect_uris": clean_uris,
                        "token_endpoint_auth_method": "none",
                    },
                )
                return

            if path == "/oauth/authorize":
                form = parse_qs(self._read_body().decode("utf-8", errors="replace"))
                tok = (form.get("owner_token") or [""])[0]
                if not app.tokens.verify_bearer(f"Bearer {tok}"):
                    self._send_html(HTTPStatus.FORBIDDEN, "Invalid Command Centre token.")
                    return
                cid = (form.get("client_id") or [""])[0]
                ruri = (form.get("redirect_uri") or [""])[0]
                state = (form.get("state") or [""])[0]
                ch = (form.get("code_challenge") or [""])[0]
                client = app.orchestrator.store.get_oauth_client(cid)
                if not client or ruri not in client["redirect_uris"]:
                    self._send_html(HTTPStatus.BAD_REQUEST, "Invalid client_id or redirect_uri.")
                    return
                try:
                    code = app.create_auth_code(cid, ruri, ch)
                except ValueError as exc:
                    self._send_html(HTTPStatus.BAD_REQUEST, html.escape(str(exc)))
                    return
                sep = "&" if "?" in ruri else "?"
                loc = f"{ruri}{sep}" + urlencode({"code": code, "state": state})
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", loc)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if path == "/oauth/token":
                raw = self._read_body().decode("utf-8", errors="replace")
                form = parse_qs(raw)
                code = (form.get("code") or [""])[0]
                cid = (form.get("client_id") or [""])[0]
                ruri = (form.get("redirect_uri") or [""])[0]
                verifier = (form.get("code_verifier") or [""])[0]
                access = app.exchange_auth_code(code, cid, ruri, verifier)
                if not access:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_grant"})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "access_token": access,
                        "token_type": "Bearer",
                        "expires_in": 86400,
                    },
                )
                return

            if path == "/mcp":
                if not app.is_authorized(self.headers, allow_local_cookie=False):
                    base = self._base_url()
                    self._send_json(
                        HTTPStatus.UNAUTHORIZED,
                        {"error": "Authentication required for /mcp."},
                        {"WWW-Authenticate": f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource"'},
                    )
                    return
                body, err = self._read_json()
                if err or body is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": err})
                    return
                rpc_resp = app.mcp.handle_rpc(body)
                self._send_json(HTTPStatus.OK, rpc_resp)
                return

            if not app.is_authorized(self.headers, allow_local_cookie=True):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
                return

            body, err = self._read_json()
            if err or body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": err})
                return

            if path == "/api/projects":
                try:
                    proj = app.orchestrator.register_project(
                        project_id=str(body.get("id") or body.get("project_id") or body.get("name") or ""),
                        name=str(body.get("name") or ""),
                        path=str(body.get("path") or ""),
                        test_command=str(body.get("test_command") or ""),
                        default_mode=str(body.get("default_mode") or "read_only"),
                        kind=body.get("kind"),
                        description=str(body.get("description") or ""),
                    )
                    self._send_json(HTTPStatus.CREATED, {"project": proj})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/tasks":
                try:
                    t = app.orchestrator.submit_task(
                        project_id=str(body.get("project_id", "bucky")),
                        title=str(body.get("title", "Task")),
                        prompt=str(body.get("prompt", "")),
                        agent=str(body.get("agent", "codex")),
                        mode=str(body.get("mode", "read_only")),
                        run_async=not bool(body.get("wait", False)),
                        auto_execute=bool(body.get("auto_execute", True)),
                    )
                    self._send_json(HTTPStatus.CREATED, t)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/delegate":
                try:
                    res = app.orchestrator.delegate_goal(
                        project_id=str(body.get("project_id", "bucky")),
                        goal=str(body.get("goal", "")),
                        agents=body.get("agents"),
                        mode=str(body.get("mode", "read_only")),
                        reviewer_agent=body.get("reviewer_agent"),
                        wait=bool(body.get("wait", False)),
                    )
                    self._send_json(HTTPStatus.CREATED, res)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/emperor/run":
                try:
                    res = app.orchestrator.run_emperor_workflow(
                        project_id=str(body.get("project_id", "bucky")),
                        goal=str(body.get("goal", "")),
                        mode=str(body.get("mode", "read_only")),
                        tasks_plan=body.get("tasks_plan"),
                        agents=body.get("agents"),
                        wait=bool(body.get("wait", False)),
                    )
                    self._send_json(HTTPStatus.CREATED, res)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/plan":
                try:
                    plan = app.orchestrator.plan_objective(
                        project_id=str(body.get("project_id", "bucky")),
                        goal=str(body.get("goal", "")),
                        mode=body.get("mode"),
                    )
                    self._send_json(HTTPStatus.OK, {"plan": plan})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/auto":
                try:
                    res = app.orchestrator.smart_run(
                        project_id=str(body.get("project_id", "bucky")),
                        goal=str(body.get("goal", "")),
                        mode=body.get("mode"),
                        preview_only=bool(body.get("preview_only", False)),
                        wait=bool(body.get("wait", False)),
                    )
                    self._send_json(HTTPStatus.CREATED, res)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/workflows":
                try:
                    wf = app.orchestrator.create_workflow_template(
                        name=str(body.get("name") or ""),
                        project_id=str(body.get("project_id") or ""),
                        prompt=str(body.get("prompt") or ""),
                        mode=str(body.get("mode") or "read_only"),
                        agent=str(body.get("agent") or ""),
                        description=str(body.get("description") or ""),
                    )
                    self._send_json(HTTPStatus.CREATED, {"workflow": wf})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_wf_run = re.fullmatch(r"/api/workflows/([a-zA-Z0-9_-]+)/run", path)
            if m_wf_run:
                try:
                    res = app.orchestrator.run_workflow_template(
                        m_wf_run.group(1), wait=bool(body.get("wait", False))
                    )
                    self._send_json(HTTPStatus.CREATED, res)
                except ValueError as exc:
                    code = HTTPStatus.NOT_FOUND if "unknown workflow" in str(exc).lower() else HTTPStatus.BAD_REQUEST
                    self._send_json(code, {"error": str(exc)})
                return

            if path == "/api/emperor/brief":
                try:
                    res = app.orchestrator.build_emperor_brief(
                        project_id=str(body.get("project_id", "bucky")),
                        goal=str(body.get("goal", "")),
                    )
                    self._send_json(HTTPStatus.OK, res)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_cancel = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/cancel", path)
            if m_cancel:
                res = app.orchestrator.cancel_task(m_cancel.group(1))
                if not res:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown task '{m_cancel.group(1)}'."})
                    return
                self._send_json(HTTPStatus.OK, res)
                return

            m_retry = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/retry", path)
            if m_retry:
                try:
                    res = app.orchestrator.retry_task(
                        m_retry.group(1),
                        mode=body.get("mode"),
                        agent=body.get("agent"),
                        run_async=not bool(body.get("wait", False)),
                    )
                    self._send_json(HTTPStatus.CREATED, res)
                except ValueError as exc:
                    code = HTTPStatus.NOT_FOUND if "unknown task" in str(exc).lower() else HTTPStatus.BAD_REQUEST
                    self._send_json(code, {"error": str(exc)})
                return

            m_exec_planned = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/execute", path)
            if m_exec_planned:
                try:
                    res = app.orchestrator.execute_planned_task(
                        m_exec_planned.group(1), run_async=not bool(body.get("wait", False))
                    )
                    self._send_json(HTTPStatus.OK, res)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_del_post = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/deliverables", path)
            if m_del_post:
                try:
                    d = app.orchestrator.register_deliverable(
                        task_id=m_del_post.group(1),
                        relative_path=str(body.get("relative_path") or ""),
                        content=str(body.get("content") or ""),
                        kind=str(body.get("kind") or "report"),
                        title=str(body.get("title") or ""),
                    )
                    self._send_json(HTTPStatus.CREATED, {"deliverable": d})
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_clean_wt = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/cleanup_worktree", path)
            if m_clean_wt:
                try:
                    self._send_json(
                        HTTPStatus.OK,
                        app.orchestrator.cleanup_task_worktree(m_clean_wt.group(1), decided_by="owner"),
                    )
                except (ValueError, PermissionError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_rev = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/review", path)
            if m_rev:
                try:
                    rev = app.orchestrator.run_independent_review(
                        m_rev.group(1), reviewer_agent=body.get("reviewer_agent")
                    )
                    self._send_json(HTTPStatus.OK, rev)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_apr = re.fullmatch(r"/api/approvals/([a-zA-Z0-9_-]+)/decide", path)
            if m_apr:
                try:
                    res = app.orchestrator.decide_approval(
                        m_apr.group(1),
                        approved=bool(body.get("approved", False)),
                        decided_by="owner",
                        note=str(body.get("note", "")),
                        run_async=bool(body.get("run_async", True)),
                    )
                    self._send_json(HTTPStatus.OK, res)
                except (ValueError, PermissionError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_conf = re.fullmatch(r"/api/conflicts/([a-zA-Z0-9_-]+)/resolve", path)
            if m_conf:
                try:
                    res = app.orchestrator.resolve_conflict(
                        m_conf.group(1),
                        owner_choice=str(body.get("owner_choice", "")),
                        decided_by="owner",
                        resolution_notes=str(body.get("resolution_notes", "")),
                    )
                    self._send_json(HTTPStatus.OK, res)
                except (ValueError, PermissionError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            m_repo = re.fullmatch(r"/api/projects/([a-zA-Z0-9_-]+)/repomix", path)
            if m_repo:
                proj = app.orchestrator.store.get_project(m_repo.group(1))
                if not proj:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown project '{m_repo.group(1)}'."})
                    return
                out_file = app.orchestrator.config.logs_dir / f"{m_repo.group(1)}_repomix.md"
                res = app.orchestrator.toolkit.pack_with_repomix(Path(proj["path"]), out_file)
                self._send_json(HTTPStatus.OK, res)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if not app.is_authorized(self.headers, allow_local_cookie=True):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
                return
            m_wf_del = re.fullmatch(r"/api/workflows/([a-zA-Z0-9_-]+)", path)
            if m_wf_del:
                ok = app.orchestrator.store.delete_workflow(m_wf_del.group(1))
                self._send_json(
                    HTTPStatus.OK if ok else HTTPStatus.NOT_FOUND,
                    {"deleted": ok} if ok else {"error": "Workflow not found"},
                )
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    return Handler


def start_server(
    app: CommandCentreWebApp,
    host: str = "127.0.0.1",
    port: int = 8787,
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_http_handler(app))
