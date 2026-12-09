#!/usr/bin/env bash
# min-tokens SessionStart: inject rules unless kill-switch present; note project state.md. Always exit 0.
off="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.min-tokens-off"
payload="$(cat)"
[ -f "$off" ] && exit 0
# Our own recovery subprocess is a Claude Code session too: inject nothing and,
# above all, do not launch another recovery from inside one.
[ -n "$MIN_TOKENS_CHILD" ] && exit 0

dir="$(cd "$(dirname "$0")" && pwd)"
# HARD LIMIT: Claude Code 2.1.x persists hook output over 10,000 chars to a file
# and shows the model only the first 2,000. v4 printed ~12.5K, so everything past
# rule 2 (including the whole response contract) never reached the model.
# tests/t_gate.py fails the build if this script's output reaches 9,500 chars.
state=".claude/state.md"
if [ -f "$state" ]; then
  if grep -q '<!-- state v6 -->' "$state" 2>/dev/null; then
    # Deterministic, move-only, no model call: overflow goes verbatim to log.md.
    python3 "$dir/state_tool.py" fix "$state" >/dev/null 2>&1
    kind=""
  else
    kind=" It is in the old diary format: grep its headings and read only what you need. When you next save, run the state tool with migrate and rewrite it to the schema it prints."
  fi
  chars=$(wc -c < "$state" 2>/dev/null | tr -d ' ')
  upd=$(sed -n 's/^# *[Ss][Tt][Aa][Tt][Ee].*updated \([0-9-]*\).*/\1/p' "$state" | head -1)
  [ -z "$upd" ] && upd=$(date -r "$state" +%Y-%m-%d 2>/dev/null)
  hist=""
  [ -f ".claude/log.md" ] && hist=" History is in .claude/log.md ($(( $(wc -c < .claude/log.md | tr -d ' ') / 1000 ))K chars): grep it, never read it whole."
  [ -d ".claude/threads" ] && hist="$hist Verbatim prose of past threads is in .claude/threads/: grep it, never read it whole."
  printf 'PRIOR SESSION STATE: .claude/state.md exists (%sK chars, ~%sK tokens, updated %s). If the request concerns this project, read it before exploring the code: it carries the previous thread'"'"'s context.%s%s\n' \
    "$((chars / 1000))" "$((chars / 4000))" "${upd:-?}" "$kind" "$hist"
fi
printf 'State tool: python3 "%s/state_tool.py" check | fix | migrate | template\n\n' "$dir"

cat "$dir/rules.md" 2>/dev/null
echo
cat "$dir/style.md" 2>/dev/null

# Dump an earlier thread's unsaved prose to .claude/threads/ (no model call).
# DETACHED with all fds closed: it takes tens of seconds (a separate `claude -p`
# call) and this hook has a 5s timeout; an inherited stdout would also hold the
# hook's pipe open. It writes state.md on disk, never into this thread's context.
printf '%s' "$payload" | nohup python3 "$dir/recover.py" >/dev/null 2>&1 &

# Guard self-test (detached, ~5ms of work): silent when it passes; a failure becomes a
# health event shown under the next reply plus a macOS notification.
printf '%s' "$payload" | nohup python3 "$dir/guard.py" selftest >/dev/null 2>&1 &

exit 0
