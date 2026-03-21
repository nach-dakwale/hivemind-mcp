"""
Hivemind MCP - Inter-agent communication for AI coding sessions.

Each CLI (Claude Code, Gemini, Codex, Qwen, OpenCode) spawns its own
stdio MCP instance. All instances share a SQLite database so agents
can see each other, share status, and exchange messages.
"""
from __future__ import annotations

import json
import os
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

def _ensure_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=5)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=3000")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS agents (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            cli TEXT NOT NULL,
            pid INTEGER,
            cwd TEXT,
            status TEXT DEFAULT '',
            project TEXT DEFAULT '',
            files TEXT DEFAULT '[]',
            registered_at REAL NOT NULL,
            last_heartbeat REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_agent TEXT NOT NULL,
            to_agent TEXT,
            channel TEXT DEFAULT 'general',
            content TEXT NOT NULL,
            created_at REAL NOT NULL,
            read_by TEXT DEFAULT '[]'
        );
        CREATE TABLE IF NOT EXISTS locks (
            path TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL,
            acquired_at REAL NOT NULL,
            reason TEXT DEFAULT ''
        );
    """)
    return conn


def _db():
    return _ensure_db()


def _cleanup_stale(conn: sqlite3.Connection, max_age: float = 300):
    """Remove agents that haven't heartbeated in max_age seconds."""
    cutoff = time.time() - max_age
    conn.execute("DELETE FROM agents WHERE last_heartbeat < ?", (cutoff,))
    conn.execute("DELETE FROM locks WHERE agent_id NOT IN (SELECT id FROM agents)")
    conn.commit()


def _agent_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["files"] = json.loads(d.get("files", "[]"))
    d["alive"] = (time.time() - d["last_heartbeat"]) < 300
    return d


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------

mcp = FastMCP("hivemind")


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@mcp.tool()
def register(name: str, cli: str, cwd: str = "", project: str = "") -> dict:
    """Register this agent session with Hivemind.

    Call this once when your session starts. Returns your agent ID.
    The ID is used for all subsequent calls.

    Args:
        name: A short name for this session (e.g. "claude-backend", "gemini-frontend")
        cli: Which CLI tool this is (claude-code, gemini, codex, qwen, opencode, other)
        cwd: Working directory for this session
        project: Project name this session is working on
    """
    conn = _db()
    _cleanup_stale(conn)
    agent_id = uuid.uuid4().hex[:12]
    now = time.time()
    conn.execute(
        "INSERT INTO agents (id, name, cli, pid, cwd, project, registered_at, last_heartbeat) VALUES (?,?,?,?,?,?,?,?)",
        (agent_id, name, cli, os.getpid(), cwd or os.getcwd(), project, now, now),
    )
    conn.commit()
    conn.close()
    return {"agent_id": agent_id, "message": f"Registered as '{name}' ({cli}). Use this agent_id for all calls."}


@mcp.tool()
def heartbeat(agent_id: str, status: str = "", project: str = "", files: list[str] | None = None) -> dict:
    """Send a heartbeat and optionally update your status.

    Call this periodically (every 60s) to stay visible. Also use it to
    update what you're working on.

    Args:
        agent_id: Your agent ID from register()
        status: What you're currently doing (e.g. "fixing auth bug in login.ts")
        project: Project name you're working on
        files: List of file paths you're actively editing
    """
    conn = _db()
    updates = ["last_heartbeat = ?"]
    params: list[Any] = [time.time()]
    if status:
        updates.append("status = ?")
        params.append(status)
    if project:
        updates.append("project = ?")
        params.append(project)
    if files is not None:
        updates.append("files = ?")
        params.append(json.dumps(files))
    params.append(agent_id)
    conn.execute(f"UPDATE agents SET {', '.join(updates)} WHERE id = ?", params)
    conn.commit()
    conn.close()
    return {"ok": True}


@mcp.tool()
def list_agents(include_stale: bool = False) -> list[dict]:
    """List all active agent sessions.

    See who else is working, what they're doing, and what files they have open.

    Args:
        include_stale: Include agents that haven't heartbeated recently
    """
    conn = _db()
    if not include_stale:
        _cleanup_stale(conn)
    rows = conn.execute("SELECT * FROM agents ORDER BY last_heartbeat DESC").fetchall()
    conn.close()
    return [_agent_dict(r) for r in rows]


@mcp.tool()
def get_overview(agent_id: str = "") -> dict:
    """Get a full situational awareness snapshot.

    Returns all active agents, their status, any unread messages for you,
    and any file locks. This is your "what's going on?" call.

    Args:
        agent_id: Your agent ID (to check for messages addressed to you)
    """
    conn = _db()
    _cleanup_stale(conn)

    agents = [_agent_dict(r) for r in conn.execute("SELECT * FROM agents ORDER BY last_heartbeat DESC").fetchall()]

    # Get unread messages for this agent
    unread = []
    if agent_id:
        rows = conn.execute(
            "SELECT * FROM messages WHERE (to_agent = ? OR to_agent IS NULL) AND read_by NOT LIKE ? ORDER BY created_at DESC LIMIT 20",
            (agent_id, f'%"{agent_id}"%'),
        ).fetchall()
        unread = [dict(r) for r in rows]

    locks = [dict(r) for r in conn.execute("SELECT * FROM locks").fetchall()]
    conn.close()

    return {
        "agents": agents,
        "unread_messages": unread,
        "active_locks": locks,
        "total_agents": len(agents),
    }


@mcp.tool()
def send_message(agent_id: str, content: str, to_agent: str = "", channel: str = "general") -> dict:
    """Send a message to another agent or broadcast to all.

    Use this to coordinate work, warn about conflicts, request help,
    or share discoveries.

    Args:
        agent_id: Your agent ID (the sender)
        content: The message content
        to_agent: Target agent ID. Leave empty to broadcast to all agents.
        channel: Channel name for organization (general, alerts, coordination)
    """
    conn = _db()
    conn.execute(
        "INSERT INTO messages (from_agent, to_agent, channel, content, created_at, read_by) VALUES (?,?,?,?,?,?)",
        (agent_id, to_agent or None, channel, content, time.time(), "[]"),
    )
    conn.commit()
    conn.close()
    return {"sent": True, "to": to_agent or "all"}


@mcp.tool()
def get_messages(agent_id: str = "", channel: str = "", limit: int = 20, unread_only: bool = True) -> list[dict]:
    """Get messages from the shared message bus.

    Args:
        agent_id: Your agent ID (marks messages as read)
        channel: Filter by channel name
        limit: Max messages to return
        unread_only: Only show messages you haven't read yet
    """
    conn = _db()
    conditions = []
    params: list[Any] = []

    if agent_id and unread_only:
        conditions.append("read_by NOT LIKE ?")
        params.append(f'%"{agent_id}"%')

    if agent_id:
        conditions.append("(to_agent = ? OR to_agent IS NULL)")
        params.append(agent_id)

    if channel:
        conditions.append("channel = ?")
        params.append(channel)

    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    params.append(limit)

    rows = conn.execute(
        f"SELECT * FROM messages {where} ORDER BY created_at DESC LIMIT ?", params
    ).fetchall()
    messages = [dict(r) for r in rows]

    # Mark as read
    if agent_id and messages:
        for msg in messages:
            read_by = json.loads(msg.get("read_by", "[]"))
            if agent_id not in read_by:
                read_by.append(agent_id)
                conn.execute(
                    "UPDATE messages SET read_by = ? WHERE id = ?",
                    (json.dumps(read_by), msg["id"]),
                )
        conn.commit()

    conn.close()
    return messages


@mcp.tool()
def lock_file(agent_id: str, path: str, reason: str = "") -> dict:
    """Acquire a lock on a file path to prevent edit conflicts.

    Other agents can see what's locked and by whom. Locks are advisory,
    not enforced, but agents should check before editing shared files.

    Args:
        agent_id: Your agent ID
        path: File path to lock (absolute or relative)
        reason: Why you need this lock
    """
    conn = _db()
    existing = conn.execute("SELECT * FROM locks WHERE path = ?", (path,)).fetchone()
    if existing and existing["agent_id"] != agent_id:
        agent = conn.execute("SELECT name, cli FROM agents WHERE id = ?", (existing["agent_id"],)).fetchone()
        conn.close()
        holder = f"{agent['name']} ({agent['cli']})" if agent else existing["agent_id"]
        return {"locked": False, "held_by": holder, "reason": existing["reason"]}

    conn.execute(
        "INSERT OR REPLACE INTO locks (path, agent_id, acquired_at, reason) VALUES (?,?,?,?)",
        (path, agent_id, time.time(), reason),
    )
    conn.commit()
    conn.close()
    return {"locked": True, "path": path}


@mcp.tool()
def unlock_file(agent_id: str, path: str) -> dict:
    """Release a file lock you hold.

    Args:
        agent_id: Your agent ID
        path: File path to unlock
    """
    conn = _db()
    conn.execute("DELETE FROM locks WHERE path = ? AND agent_id = ?", (path, agent_id))
    conn.commit()
    conn.close()
    return {"unlocked": True, "path": path}


@mcp.tool()
def check_conflicts(agent_id: str, files: list[str]) -> dict:
    """Check if any files you want to edit are being worked on by other agents.

    Args:
        agent_id: Your agent ID
        files: List of file paths you plan to edit
    """
    conn = _db()
    _cleanup_stale(conn)

    conflicts = []
    for f in files:
        # Check locks
        lock = conn.execute("SELECT * FROM locks WHERE path = ? AND agent_id != ?", (f, agent_id)).fetchone()
        if lock:
            agent = conn.execute("SELECT name, cli FROM agents WHERE id = ?", (lock["agent_id"],)).fetchone()
            conflicts.append({
                "file": f,
                "type": "locked",
                "by_agent": agent["name"] if agent else lock["agent_id"],
                "reason": lock["reason"],
            })

        # Check if any other agent lists this file
        rows = conn.execute(
            "SELECT id, name, cli FROM agents WHERE id != ? AND files LIKE ?",
            (agent_id, f'%"{f}"%'),
        ).fetchall()
        for row in rows:
            conflicts.append({
                "file": f,
                "type": "being_edited",
                "by_agent": f"{row['name']} ({row['cli']})",
            })

    conn.close()
    return {"conflicts": conflicts, "clear": len(conflicts) == 0}


@mcp.tool()
def deregister(agent_id: str) -> dict:
    """Deregister this agent session (call when your session ends).

    Cleans up your registration, releases your locks, and notifies others.

    Args:
        agent_id: Your agent ID
    """
    conn = _db()
    agent = conn.execute("SELECT name, cli FROM agents WHERE id = ?", (agent_id,)).fetchone()
    conn.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
    conn.execute("DELETE FROM locks WHERE agent_id = ?", (agent_id,))
    if agent:
        conn.execute(
            "INSERT INTO messages (from_agent, to_agent, channel, content, created_at, read_by) VALUES (?,?,?,?,?,?)",
            (agent_id, None, "system", f"{agent['name']} ({agent['cli']}) has left the session", time.time(), "[]"),
        )
    conn.commit()
    conn.close()
    return {"deregistered": True}
