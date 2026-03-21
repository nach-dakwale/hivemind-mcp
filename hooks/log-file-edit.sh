#!/bin/bash
# Hivemind PostToolUse hook for Claude Code
# Logs file edits/writes to the shared Hivemind database.
# Runs after Edit and Write tool calls.

set -e

DB_PATH="${HIVEMIND_DB:-$HOME/.hivemind/hivemind.db}"
mkdir -p "$(dirname "$DB_PATH")"

# Read tool input from stdin (Claude Code passes JSON)
INPUT=$(cat)

# Extract tool name and file path
TOOL_NAME=$(echo "$INPUT" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('tool_name',''))" 2>/dev/null || echo "")
FILE_PATH=$(echo "$INPUT" | python3 -c "
import sys, json
d = json.load(sys.stdin)
inp = d.get('tool_input', {})
print(inp.get('file_path', inp.get('path', '')))
" 2>/dev/null || echo "")

if [ -z "$FILE_PATH" ]; then
    exit 0
fi

# Determine action
ACTION="edit"
if [ "$TOOL_NAME" = "Write" ]; then
    ACTION="create"
fi

# Get or create session ID (use PID of parent Claude process)
PPID_CLAUDE=${PPID:-$$}

# Find agent ID for this process tree
AGENT_ID=$(sqlite3 "$DB_PATH" "SELECT id FROM agents WHERE pid = $PPID_CLAUDE LIMIT 1" 2>/dev/null || echo "")

# If no agent registered yet, use a placeholder based on PID
if [ -z "$AGENT_ID" ]; then
    AGENT_ID="hook-${PPID_CLAUDE}"
fi

# Log the file change
TIMESTAMP=$(python3 -c "import time; print(time.time())")
sqlite3 "$DB_PATH" "INSERT INTO file_events (agent_id, path, action, timestamp) VALUES ('${AGENT_ID}', '${FILE_PATH}', '${ACTION}', ${TIMESTAMP});" 2>/dev/null || true
