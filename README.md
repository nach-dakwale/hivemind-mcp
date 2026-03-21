# Hivemind MCP

Inter-agent communication for AI coding sessions. Run 6 CLI agents (Claude Code, Gemini, Codex, Qwen, OpenCode) and let them see each other, share status, and coordinate work.

## How it works

Each CLI spawns its own MCP server instance via stdio. All instances share a SQLite database (`~/.hivemind/hivemind.db`) so agents can:

- **See who's active** and what they're working on
- **Send messages** to specific agents or broadcast to all
- **Lock files** to prevent edit conflicts
- **Check for conflicts** before editing shared files

## Install

```bash
cd ~/projects/hivemind-mcp
pip install -r requirements.txt
```

## Configure

Add to your Claude Code MCP config (`~/.claude/.mcp.json`):

```json
{
  "mcpServers": {
    "hivemind": {
      "command": "python3",
      "args": ["server.py"],
      "cwd": "/path/to/hivemind-mcp"
    }
  }
}
```

For other CLIs, use their MCP configuration format with the same command.

## Tools

| Tool | Description |
|------|-------------|
| `register` | Register this session (returns agent_id) |
| `heartbeat` | Stay alive + update status/project/files |
| `list_agents` | See all active sessions |
| `get_overview` | Full situational awareness snapshot |
| `send_message` | Message one agent or broadcast |
| `get_messages` | Read your inbox |
| `lock_file` | Advisory lock on a file path |
| `unlock_file` | Release a lock |
| `check_conflicts` | Check if files are being edited by others |
| `deregister` | Clean up when session ends |
