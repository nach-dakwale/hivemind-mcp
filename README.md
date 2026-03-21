# Hivemind MCP

Passive inter-agent awareness for AI coding sessions. Run multiple CLI agents (Claude Code, Gemini, Codex, Qwen, OpenCode) and they automatically see each other, track file changes, and share discoveries.

## Philosophy

Agents should NOT have to opt into coordination. Hivemind is designed to be invisible:

- **Auto-registers** on first tool call (no setup by the agent)
- **Auto-deregisters** when the process exits (no cleanup)
- **Detects stale sessions** by checking if the PID is still alive (no heartbeat needed)
- **Tracks file edits** via Claude Code hooks (no agent cooperation needed)

## Tools

| Tool | Purpose | Agent effort |
|------|---------|-------------|
| `get_context` | Full situational awareness: who's active, what changed, discoveries, conflicts | Zero-cost read |
| `update_status` | Declare what you're working on | Optional |
| `share` | Post a discovery or warning for other agents | When useful |
| `log_file_change` | Record file edits (auto-called by hook) | Automatic |

## What agents see

When any agent calls `get_context`, they get:

```
AGENTS:
  [claude-code] sway - refactoring auth module (seen 5s ago) << YOU
  [gemini] sway - building login page (seen 12s ago)
  [codex] autoswipe - fixing swipe algorithm (seen 3s ago)

FILE CHANGES (last hour):
  gemini edited src/pages/login.tsx (2m ago)
  codex edited src/swipe.ts (1m ago)

DISCOVERIES:
  [rate-limit] API returns 429 after 50 req/min (5m ago)

WARNINGS:
  ! gemini is also working on 'sway'
```

## Install

```bash
cd ~/projects/hivemind-mcp
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Configured for

All 5 CLIs are pre-configured:

- **Claude Code**: `~/.claude/.mcp.json`
- **Gemini CLI**: `~/.gemini/settings.json`
- **Codex CLI**: `~/.codex/config.toml`
- **Qwen CLI**: `~/.qwen/settings.json`
- **OpenCode**: `~/.config/opencode/config.json`

Claude Code also has a PostToolUse hook (`hooks/log-file-edit.sh`) that automatically logs file edits to the shared database.

## Data

Shared state lives in `~/.hivemind/hivemind.db` (SQLite with WAL mode for concurrent access). File events and discoveries auto-prune after 1 hour.
