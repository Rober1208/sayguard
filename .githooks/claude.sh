#!/bin/sh
# Claude Code 的 hook（設定在 .claude/settings.json）：自動帶入 GitHub 上的新留言、結束前提醒待命
. "$(dirname "$0")/_python.sh" || exit 0
exec "$PY" "$(dirname "$0")/../tools/team.py" hook "claude-$1"
