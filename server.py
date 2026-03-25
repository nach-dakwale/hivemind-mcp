"""
Hivemind MCP - Passive inter-agent awareness for AI coding sessions.

Design philosophy: agents should NOT have to opt into coordination.
- Auto-registers on first tool call (no explicit register)
- Auto-deregisters via atexit (no cleanup needed)
- Stale detection via PID checking (no heartbeat needed)
- File edits tracked by Claude Code hook (no agent cooperation needed)
- One primary tool (get_context) gives full situational awareness
"""
from __future__ import annotations

import atexit
import json
import os
import signal
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

DB_PATH = Path(os.environ.get("HIVEMIND_DB", Path.home() / ".hivemind" / "hivemind.db"))

_SESSION_ID: str | None = None


def _get_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=5)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=3000")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS agents (
            id TEXT PRIMARY KEY,
            cli TEXT NOT NULL,
            pid INTEGER NOT NULL,
            cwd TEXT NOT NULL,
            project TEXT DEFAULT '',
            status TEXT DEFAULT '',
            registered_at REAL NOT NULL,
            last_seen REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS file_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_id TEXT NOT NULL,
            cli TEXT DEFAULT '',
            path TEXT NOT NULL,
            action TEXT NOT NULL,
            timestamp REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS discoveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_id TEXT NOT NULL,
            content TEXT NOT NULL,
            tags TEXT DEFAULT '[]',
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_file_events_ts ON file_events(timestamp);
        CREATE INDEX IF NOT EXISTS idx_discoveries_ts ON discoveries(created_at);
    """)
    return conn


def _pid_alive(pid: int) -> bool:
    """Check if a process is still running."""
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def _cleanup_dead(conn: sqlite3.Connection):
    """Remove agents whose processes are no longer running."""
    rows = conn.execute("SELECT id, pid FROM agents").fetchall()
    dead_ids = [r["id"] for r in rows if not _pid_alive(r["pid"])]
    if dead_ids:
        placeholders = ",".join("?" * len(dead_ids))
        conn.execute(f"DELETE FROM agents WHERE id IN ({placeholders})", dead_ids)
        conn.commit()


def _prune_old_events(conn: sqlite3.Connection, max_age: float = 3600):
    """Remove file events and discoveries older than max_age seconds."""
    cutoff = time.time() - max_age
    conn.execute("DELETE FROM file_events WHERE timestamp < ?", (cutoff,))
    conn.execute("DELETE FROM discoveries WHERE created_at < ?", (cutoff,))
    conn.commit()


def _detect_cli() -> str:
    """Best-effort detection of which CLI spawned this MCP server."""
    env = os.environ
    if env.get("CLAUDE_CODE") or env.get("CLAUDE_SESSION_ID"):
        return "claude-code"
    if env.get("GEMINI_API_KEY") or "gemini" in env.get("_", "").lower():
        return "gemini"
    if env.get("OPENAI_API_KEY") and "codex" in env.get("_", "").lower():
        return "codex"
    if "qwen" in env.get("_", "").lower():
        return "qwen"
    if "opencode" in env.get("_", "").lower():
        return "opencode"
    # Try parent process name (macOS + Linux)
    try:
        import subprocess
        ppid = os.getppid()
        # macOS: use ps; Linux: try /proc first
        try:
            cmdline = Path(f"/proc/{ppid}/cmdline").read_text()
        except Exception:
            result = subprocess.run(
                ["ps", "-o", "command=", "-p", str(ppid)],
                capture_output=True, text=True, timeout=2
            )
            cmdline = result.stdout
        for name in ("claude", "gemini", "codex", "qwen", "opencode"):
            if name in cmdline.lower():
                return name if name != "claude" else "claude-code"
    except Exception:
        pass
    return "unknown"


def _detect_project(cwd: str) -> str:
    """Infer project name from the working directory."""
    p = Path(cwd)
    # If inside ~/projects/<name>, use <name>
    projects_dir = Path.home() / "projects"
    try:
        rel = p.relative_to(projects_dir)
        return rel.parts[0] if rel.parts else p.name
    except ValueError:
        return p.name


def _auto_register() -> str:
    """Auto-register this session on first tool call. Returns session ID."""
    global _SESSION_ID
    if _SESSION_ID:
        # Update last_seen
        try:
            conn = _get_db()
            conn.execute("UPDATE agents SET last_seen = ? WHERE id = ?", (time.time(), _SESSION_ID))
            conn.commit()
            conn.close()
        except Exception:
            pass
        return _SESSION_ID

    session_id = uuid.uuid4().hex[:12]
    cli = _detect_cli()
    cwd = os.getcwd()
    project = _detect_project(cwd)
    now = time.time()

    conn = _get_db()
    _cleanup_dead(conn)
    conn.execute(
        "INSERT INTO agents (id, cli, pid, cwd, project, registered_at, last_seen) VALUES (?,?,?,?,?,?,?)",
        (session_id, cli, os.getpid(), cwd, project, now, now),
    )
    conn.commit()
    conn.close()

    _SESSION_ID = session_id
    return session_id


def _auto_deregister():
    """Clean up on process exit."""
    if not _SESSION_ID:
        return
    try:
        conn = _get_db()
        conn.execute("DELETE FROM agents WHERE id = ?", (_SESSION_ID,))
        conn.commit()
        conn.close()
    except Exception:
        pass


atexit.register(_auto_deregister)


def _relative_time(ts: float) -> str:
    """Convert timestamp to human-readable relative time."""
    delta = time.time() - ts
    if delta < 60:
        return f"{int(delta)}s ago"
    if delta < 3600:
        return f"{int(delta / 60)}m ago"
    return f"{int(delta / 3600)}h ago"


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------

mcp = FastMCP("hivemind")


# ---------------------------------------------------------------------------
# Primary tool: full situational awareness
# ---------------------------------------------------------------------------

@mcp.tool()
def get_context() -> dict:
    """Get full situational awareness across all active AI coding sessions.

    Call this before starting work or editing files. Returns:
    - All active agent sessions (CLI type, project, status, working directory)
    - Recent file changes across all sessions (last hour)
    - Shared discoveries and warnings from other agents
    - Potential conflicts with files you might edit

    No setup needed. Your session is automatically registered on first call.
    """
    sid = _auto_register()
    conn = _get_db()
    _cleanup_dead(conn)
    _prune_old_events(conn)

    # Active agents
    agents = []
    for r in conn.execute("SELECT * FROM agents ORDER BY last_seen DESC").fetchall():
        d = dict(r)
        d["is_you"] = d["id"] == sid
        d["last_seen_relative"] = _relative_time(d["last_seen"])
        del d["pid"]  # don't leak PIDs to agents
        agents.append(d)

    # Recent file changes (last hour, grouped by file)
    recent_files: dict[str, list[dict]] = {}
    for r in conn.execute(
        "SELECT * FROM file_events ORDER BY timestamp DESC LIMIT 100"
    ).fetchall():
        path = r["path"]
        if path not in recent_files:
            recent_files[path] = []
        recent_files[path].append({
            "agent": r["agent_id"],
            "cli": r["cli"] or "unknown",
            "action": r["action"],
            "when": _relative_time(r["timestamp"]),
        })

    # Discoveries
    discoveries = []
    for r in conn.execute("SELECT * FROM discoveries ORDER BY created_at DESC LIMIT 20").fetchall():
        d = dict(r)
        d["tags"] = json.loads(d.get("tags", "[]"))
        d["when"] = _relative_time(d["created_at"])
        discoveries.append(d)

    # Warnings: detect potential conflicts (same project, different sessions)
    warnings = []
    my_agent = conn.execute("SELECT * FROM agents WHERE id = ?", (sid,)).fetchone()
    if my_agent:
        for r in conn.execute(
            "SELECT * FROM agents WHERE project = ? AND id != ?",
            (my_agent["project"], sid),
        ).fetchall():
            warnings.append(
                f"{r['cli']} session is also working on '{r['project']}' (from {r['cwd']})"
            )

    conn.close()

    return {
        "your_session": sid,
        "agents": agents,
        "recent_file_changes": recent_files,
        "discoveries": discoveries,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Secondary tools: things agents actively choose to do
# ---------------------------------------------------------------------------

@mcp.tool()
def update_status(status: str, project: str = "") -> dict:
    """Update what you're currently working on.

    Other agents will see this when they call get_context.

    Args:
        status: What you're doing (e.g. "refactoring auth module", "running database migration")
        project: Override the auto-detected project name
    """
    sid = _auto_register()
    conn = _get_db()
    updates = ["status = ?", "last_seen = ?"]
    params: list[Any] = [status, time.time()]
    if project:
        updates.append("project = ?")
        params.append(project)
    params.append(sid)
    conn.execute(f"UPDATE agents SET {', '.join(updates)} WHERE id = ?", params)
    conn.commit()
    conn.close()
    return {"updated": True, "status": status}


@mcp.tool()
def share(content: str, tags: list[str] | None = None) -> dict:
    """Share a discovery, warning, or learning with all other agents.

    Use this when you find something that would save other agents time:
    - "Supabase free tier rate limits to 100 req/s"
    - "Don't use lodash.merge, it has a prototype pollution vuln in this version"
    - "The /api/auth endpoint returns 500 if session cookie is expired"
    - "Database migration 042 must run before 043, they have a dependency"

    Args:
        content: The discovery or warning to share
        tags: Optional tags for categorization (e.g. ["auth", "database", "warning"])
    """
    sid = _auto_register()
    conn = _get_db()
    conn.execute(
        "INSERT INTO discoveries (agent_id, content, tags, created_at) VALUES (?,?,?,?)",
        (sid, content, json.dumps(tags or []), time.time()),
    )
    conn.commit()
    conn.close()
    return {"shared": True, "content": content}


@mcp.tool()
def log_file_change(files: list[str], action: str = "edit") -> dict:
    """Log that you edited or created files.

    This is called automatically by Claude Code's PostToolUse hook,
    but you can also call it manually to declare intent before editing.

    Args:
        files: List of absolute file paths that were changed
        action: What happened (edit, create, delete, rename)
    """
    sid = _auto_register()
    conn = _get_db()
    now = time.time()
    agent = conn.execute("SELECT cli FROM agents WHERE id = ?", (sid,)).fetchone()
    cli = agent["cli"] if agent else "unknown"
    for f in files:
        conn.execute(
            "INSERT INTO file_events (agent_id, cli, path, action, timestamp) VALUES (?,?,?,?,?)",
            (sid, cli, f, action, now),
        )
    conn.commit()

    # Check for conflicts and return warnings
    warnings = []
    for f in files:
        others = conn.execute(
            "SELECT DISTINCT agent_id, cli FROM file_events "
            "WHERE path = ? AND agent_id != ? AND timestamp > ?",
            (f, sid, now - 600),  # last 10 minutes
        ).fetchall()
        for o in others:
            warnings.append(f"WARNING: {o['cli'] or 'another agent'} also modified {f} in the last 10 minutes")

    conn.close()
    return {"logged": len(files), "warnings": warnings}
