#!/usr/bin/env bash
# min-tokens PreCompact: stdout is added to the compaction summary instructions.
# Never blocks compaction: always exit 0.
payload="$(cat)"
[ -f "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.min-tokens-off" ] && exit 0
[ -n "$MIN_TOKENS_CHILD" ] && exit 0
dir="$(cd "$(dirname "$0")" && pwd)"
cat "$dir/compact-instructions.md" 2>/dev/null
# Verbatim prose of the thread so far -> .claude/threads/ (projects with a state.md
# only). Prints one line naming the file, then forks so the dump outlives the 5s timeout.
printf '%s' "$payload" | python3 "$dir/recover.py" --precompact 2>/dev/null
exit 0
