---
name: min-tokens
description: Token-usage status and session-state control for the min-tokens plugin. Use ONLY when the user explicitly types /min-tokens (optionally followed by save, debt, off, or on) or the /save shortcut. Never auto-invoke — the always-on rules are already injected by the plugin's session-start hook.
disable-model-invocation: true
---

# min-tokens

The token-economy rules are injected automatically at every session start by the plugin's hook — this skill is *only* the explicit `/min-tokens` control surface. `/min-tokens` (status), `/min-tokens debt`, `/min-tokens off`, and `/min-tokens on` are normally answered by the `context-watch.py` hook with **zero model tokens** — you should rarely see them here. `/min-tokens save` is the one subcommand that needs you (it summarizes this conversation). Read the argument and run the one matching subcommand. Keep every response ≤10 lines.

## `/min-tokens save` (shortcut: `/save`): persist state
`/save` is the same command. Both are normally answered by `context-watch.py`, which injects the procedure below directly. If that happened you already have the instructions and should NOT read this file.

`.claude/state.md` is a **state**, not a diary: what is true now, in fixed sections, one line per fact. A new thread reads it in full, so every character in it is paid for again in every session.

1. If you have not read `.claude/state.md` this session, `Read` it once. If you have, it is still in context: do not re-read.
2. **Patch with `Edit`, never re-emit it whole.** Overwrite `## Now` and `## Next` with where things stand. Add each durable fact as ONE line, conclusion first, under 300 chars. Delete entries that are no longer true; a superseded entry is deleted, not annotated.
3. **Nothing dated or narrative goes in.** No session entries, no "what I did", no results tables, no questions answered, no offers not taken up. Evidence belongs in `.claude/log.md` (append it there yourself if it is worth keeping, with a date), and the state line points to it.
4. Run `python3 "${CLAUDE_PLUGIN_ROOT}/hooks/state_tool.py" fix`. It moves anything over budget to `.claude/log.md` verbatim (sections outside the schema, lines over 300 chars, the oldest entries of an over-budget section). It never rewrites or shortens text, and no model call is involved.
5. Old-format file (no `<!-- state v6 -->` marker): run the tool with `migrate` first. It archives the whole file into `.claude/log.md` and prints the schema; then `Write` a new state.md with current facts only, and run `check`.
6. **Confirm in ONE line.** No summary, no diff, no file echo. Do not suggest clearing the thread or starting a new one: the app compacts long threads in place.

## state.md schema
```markdown
# STATE: <project> (updated YYYY-MM-DD)
<!-- state v6 -->
## Goal
<1-3 lines: what this is and why>                                  (400 chars)
## Now
<where it stands today. OVERWRITE, never append>                  (1,200)
## Next
<ordered, short>                                                   (800)
## Run
<the exact build / test / ship commands>                           (800)
## Decisions
- <decision, one-line why, date> (decided with user: do not re-ask) (1,600)
## Rejected
- <approach>: <why>. Never auto-moved: must be refusable from here (1,200)
## Gotchas
- <what bit us, in one line>                                       (1,200)
## Unverified
- <claim not yet checked: check before relying on it>              (500)
## Map
- `path`: one-line role                                            (1,000)
```
**These are the only sections, 8,000 characters in total.** A dated heading, a `## Done`, a `## Status` or a second `## Now` is a diary entry: `fix` moves it to the log. Newest entry goes first in a section, because the oldest is what `fix` moves out when the section is over budget.

`.claude/log.md` is append-only and is never loaded at session start. Grep it; never read it whole.

## executable plan artifact (for model handoff)
Rule 8 requires any plan that a cheaper model (or a fresh thread) will execute to be an *executable artifact*, not a discussion. Write the reasoning INTO each step so the executor never has to re-derive it. Save to `plan.md` and point `state.md` `## Now`/`## Next` at it before `save`.

Discursive (bad — forces re-reasoning): "We should probably update the auth middleware to handle the new token format, then make sure the tests still pass."

Executable (good):
```markdown
## Step 1 — accept new JWT `kid` header
- File: src/auth/middleware.ts:42 (`verifyToken`)
- Change: read `header.kid`; if absent, fall back to default key (current behavior)
- Why: rotated keys now stamp `kid`; missing = legacy token, must still verify
- Accept: `npm test -- auth/middleware.test.ts` green; add case for absent `kid`
## Step 2 — ...
```
Each step is self-contained: exact path/symbol, the change, the reason, and a check the executor can run without judgement calls.

## Fallback: status / debt / off / on (only if the hook is disabled)
The hook handles these for free; do this only if it didn't fire.
- **status** — run both in one Bash block, then report context size & % of ceiling, this week's weighted usage by model, and the single highest-value action ("switch to Sonnet", "/save", "/compact now", or "nothing — efficient"). Scripts under `${CLAUDE_PLUGIN_ROOT}/scripts/` (fallback: `~/.claude/plugins/cache/min-tokens/*/*/scripts/`):
  ```
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/context-size.py"
  python3 "${CLAUDE_PLUGIN_ROOT}/scripts/usage-report.py" --days 7
  ```
- **debt** — `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/debt.py"`, then print its output verbatim. Do NOT paraphrase a shortcut's ceiling and do NOT start fixing them; this is a ledger, not a work order.
- **off**: `touch "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.min-tokens-off"` (stops next session's injection; stop applying the rules now).
- **on**: `rm -f "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.min-tokens-off"`.
