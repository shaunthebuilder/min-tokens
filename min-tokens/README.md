# min-tokens

A Claude Code plugin that cuts token spend **without any regression in reasoning, planning, creativity, or deliverable quality**. One always-on rules block, a zero-token context gauge, save checkpoints at the end of a turn and in the middle of a long one, a verbatim record of every thread's prose, and a single `/min-tokens` control surface.

## Download

[min-tokens-7.0.1.zip](min-tokens-7.0.1.zip) (v7.0.1, current build).

## What changed in 7.0: the delegation guard

One prompt on 2026-12-09 spent about $52 at API prices, and 85% of it went to nine subagents. Seven were open-ended research workers: they had no budget and no stop rule. Each ran 60 to 87 turns, fetched whole pages with curl, and grew to about 290K tokens of context. v7 caps what subagents can spend with hooks, not instructions, while leaving the main thread's thinking alone at any effort level.

- **Spawn gate** (`hooks/guard.py pre`, every Agent call). Tiers are Haiku, Sonnet at medium effort, or Opus at low effort: an unnamed or wrong model and effort is rewritten in place. A brief needs `TASK`, `DONE WHEN`, `RETURN` and `BUDGET` lines (and should have `KNOWN` and `SCOPE`). A brief without them is refused twice and then let through with defaults, so work never deadlocks. Each spawn reserves its expected cost against a **$3 per-message ceiling** (`MIN_TOKENS_CEILING`), and a spawn that won't fit is refused before it starts. Forks and nested agents are refused. Ultracode workflow launches wait for your OK.
- **Caps inside each agent** (every tool call a subagent makes). Tool calls are capped at the BUDGET (at most Haiku 15, Sonnet 25, Opus 40). Context is capped at 60K, 100K and 120K respectively. The agent is warned at 80%. Raw curl or wget dumps are refused, and extended web search is switched to standard unless the brief allows it. Past 1.25 times the ceiling, every running agent is told to return what it has.
- **Typed agents**: `min-tokens:scout` (Haiku), `min-tokens:researcher` (Sonnet, no Bash) and `min-tokens:builder` (Opus, low effort). Each has a tool allowlist, a native `maxTurns` limit that holds even if hooks fail, and (scout and researcher) no CLAUDE.md. A general-purpose agent starts at about 48K tokens before doing anything.
- **Rule 11** makes Max buy judgment, not labor: think first, settle only the unknowns that change the decision, use the cheapest tier, and brief tightly.
- **Loud failure.** A watchdog (`guard.py watch`, mid-turn and at the end of each reply) compares the subagent transcripts on disk with the guard's ledger and raises an alarm for any agent it never saw. Guard errors show under the reply. Serious ones also raise a macOS notification. A self-test runs at session start. `scripts/deadman.py` is a Stop hook you install in your user settings, outside the plugin, so you're still warned if the plugin is off. The main thread is never capped, but a message that spends over $10 on it (`MIN_TOKENS_MAIN_ALERT`) raises an alert.
- **Commands**: `/min-tokens budget <dollars>` sets the ceiling for your next message. `/min-tokens guard off|on` switches the guard off or on for this session, with a warning under every reply while it's off. `/min-tokens guard` shows its status.
- **Replays** (`tests/t_guard.py`): on per-agent caps alone, before the ceiling applies, the burnt prompt's agents go from $44.01 to $8.98, and two earlier agent-heavy threads go from $81 to $25 and from $78 to $33.

**Is it working?** `python3 scripts/guard-report.py` compares agent spend, tool calls per agent, agent context and model mix before and after v7, and adds the guard's own record: caps hit, gate refusals, raised ceilings and alarms. The baseline for the 14 days before v7: 109 agents, 31% of them over 25 tool calls (p90 95, max 186), p90 context 254K, and 4 sessions whose agents cost over $10. 7.0.1 adds this script.

Install the dead-man's switch: copy `scripts/deadman.py` to `~/.claude/hooks/min-tokens-deadman.py` and add it as a `Stop` command hook in `~/.claude/settings.json`. Setting `"workflowSizeGuideline": "small"` there also keeps ultracode workflows under 5 agents (a guideline Claude Code gives the model, not a limit).

## What changed in 6.2

Built from a replay of 430 stretches of work over 100K (30 days to 2026-12-03), 108 of which ended in compaction. End-of-turn checkpoints alone came before only 59% of those compactions, because one long turn can run from under 125K into compaction without ever ending.

- **A mid-turn save at 280K.** `hooks/checkpoint.py --batch` runs after each step (PostToolBatch). Past 280K, if 40K or more has built up since the last save, it asks the model to save and then carry on with the task. It fires once per stretch, ignores subagents, and never blocks. In the replay, with every request obeyed, a save comes before 93% of compactions and the typical unsaved work drops from 123K to 35K.
- **The second end-of-turn checkpoint moved from 250K to 200K.** It costs almost the same and narrows the worst gaps.

## What changed in 6.1

Built from 30 days of transcripts (to 2026-11-30). Of 320 threads that passed 125K in projects with a `state.md`, 173 never saved once. The model-run recovery wrote nothing in that time: all 21 runs were rejected by its own shrink guard, and 48 more failed because the detached `claude -p` could not sign in.

- **The save checkpoint runs at the end of the turn, and it is required.** `hooks/checkpoint.py` is a Stop hook. When a turn ends past 125K or 250K and `state.md` has not been written since the thread crossed that line, it blocks the turn from finishing until the model has saved. Both lines re-arm after every compaction (context falling by more than 100K), so a thread that compacts three times saves in every stretch. It never blocks twice in a row. The 125K prompt backstop is gone: it fired on your next message, so it never ran in 69 of the 173 threads, and the model skipped it in 64 more.
- **A verbatim copy of every thread's prose, with no model call.** `hooks/recover.py` now writes user prompts and assistant replies (no tool output, no thinking) to `.claude/threads/<date>-<session>.md`, append-only. It runs before every compaction (auto, idle or manual) and, at the next thread start, for any earlier thread that ended with unsaved prose. `state.md` gets one pointer line under `## Unverified`, replaced each time. Nothing is summarized, so nothing can be summarized away, and it costs no tokens until a later thread greps it.
- **The `claude -p` recovery is retired**, with its budget, sign-in and rejection failure modes. The v6 file is archived at `.claude/notes/recover-v6.py`.

## What changed in 6.0

Built from a four-week audit of real usage: ten of thirteen state files had outgrown the old 20K cap (the largest was 105K), and the model-run consolidator meant to trim them was rejected 273 times out of 347.

- **`state.md` is a state, not a diary.** Fixed sections (Goal, Now, Next, Run, Decisions, Rejected, Gotchas, Unverified, Map), a character budget for each, 8,000 characters in total, one line of 300 characters at most per entry, conclusion first. `## Now` is overwritten, never appended to.
- **History goes to `.claude/log.md`.** It is append-only and never loaded at session start, so the chronology is kept without being paid for in every session.
- **A script enforces it, with no model call.** `hooks/state_tool.py fix` runs at every save and at session start. It only ever moves text, whole, into the log: sections outside the schema, over-long lines, and the oldest entries of an over-budget section. Rejected approaches are never moved out. `check` reports what is wrong, including a `## Now` that cites an old date or says "uncommitted" on a clean git tree. `migrate` archives an old-format file whole so it can be rewritten to the schema.
- **The background consolidator is retired.** Recovery of an unsaved thread still runs, and its result goes through `fix`.
- **No more "start a new thread".** Claude Code compacts a long thread in place while it sits idle (setting `idleCompaction`, on by default), and the visible history stays. The gauge, `/save` and the rules no longer tell you to clear or restart. A `PreCompact` hook (`hooks/compact-instructions.md`) tells the summariser what to keep: your last messages verbatim, decisions and rejected approaches, exact numbers and paths, what is in flight.
- **Lower the idle-compaction threshold if you want it sooner.** The app compacts idle threads from 200K tokens by default. Setting `"CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS": "150000"` under `env` in `~/.claude/settings.json` lowers it (the floor is 100000). This variable is read from the 2.1.321 binary and is not documented, so an update may change it.

## What changed in 5.0

Reviewed against Claude Code 2.1.236 and Opus 5.5.

- **The rules now actually reach the model.** Claude Code persists any hook output over 10,000 characters to a file and shows the model only the first 2,000. v4 printed about 12,500, so the model saw the cost model and rules 1 and 2, and nothing else: rules 3 to 11 and the whole response contract were invisible. v5 prints about 7,400 and a test fails the build at 9,500.
- **Rules that the harness now states itself are gone** (parallel tool calls, no casual subagents, act once you have enough information). The rest are rewritten in a calmer register. Opus 5.5 follows instructions closely, and all-caps absolutes made it over-apply them.
- **The state pointer is conditional and sized.** It tells the model how big `state.md` is and asks for a read only when the request concerns the project, instead of forcing an 11K-token read before any answer.
- **State recovery failures are visible.** The recovery call's errors go to stdout, and the log only kept stderr, so recovery failed 238 times from 2026-07-28 with blank log lines. The cause was an expired CLI login. The log now records the real error, and the end-of-reply line tells you once per session, with the fix.
- **The large-result hook is removed.** The harness now saves big tool results to a file and shows a preview, so the hook fired only in a narrow band, could misreport a saved result as "added to context", and started a Python process on every tool call.
- **The skill and `/save` command are hidden from the model** (`disable-model-invocation`), so they no longer sit in the skill list every session. Typing `/min-tokens` or `/save` still works.

## What it does (zero touch)

- **Session-start rules** (`hooks/rules.md`, ~1K tokens). The cost model first, so the model can reason about what a token in context costs rather than pattern-match, then ten rules: two output registers, surgical reads (including how to handle the harness's saved-to-file results), capped command output, fewer turns, text before screenshots, the state.md protocol, the context budget, model fit, the build-lazy ladder, and the never-economize guardrail.
- **The response contract** (`hooks/style.md`, ~0.8K tokens). How replies are written: answer first, only what changes the reader's next move, one kind of content per block, plain and precise, say who does what (D2), and every fact carrying its consequence. Three short before/after examples, because an exemplar outperforms a list of clauses. A one-line reminder is re-injected with each prompt so the contract sits next to your message instead of far behind it.
- **Context gauge.** The status line keeps context size on screen, and a Stop hook puts the same bar under every reply from 50K (`ctx ▓▓▓▓▓▓▓▓▓▓ 155K  past 150K · compacts in place after 54 min idle, or /compact now`). Both are rendered by Claude Code, not the model, so they cost zero tokens. Your prompts are never held. Set `MIN_TOKENS_HARD` to just under your auto-compact window (280000 for a 300K window) so the bar fills when compaction is near. Compliance with the response contract is logged silently to `~/.claude/min-tokens-style.log` (word count, and whether line one stated a verdict); measure it with `scripts/style-ab.py`.
- **Save checkpoints** (`hooks/checkpoint.py`). Past 280K in the middle of a turn, the model is asked to save and carry on. Past 125K and again past 200K, in each stretch between compactions, a turn cannot finish until `.claude/state.md` has been saved since the line was crossed. Projects without a `state.md` are left alone.
- **Verbatim thread record** (`hooks/recover.py`). Before every compaction, and at thread start for an earlier thread that ended unsaved, the thread's prose is appended to `.claude/threads/<date>-<session>.md`. No model call, a per-project lock, an offset per thread so nothing is written twice, and never in a project without a `state.md`. The compaction summary is told the file's path.
- **`/min-tokens`**: status (context size, this week's weighted usage by model, state.md size against its cap, and the single highest-value action). Answered by the hook with zero model tokens.
- **`/save`** (or `/min-tokens save`): patch `.claude/state.md` so the next session reads it instead of re-exploring the codebase, then run the state tool so it stays within budget. The one subcommand that runs the model.
- **`/min-tokens debt`**: every `min:` shortcut marker in the project (rule 9), grouped by file, verbatim. Zero model tokens.
- **`/min-tokens off` / `on`**: kill switch via `~/.claude/.min-tokens-off`. Zero model tokens.

## Install (local)

```bash
claude plugin marketplace add /path/to/min-tokens
claude plugin install min-tokens@min-tokens
```

To update an existing install after changing the source:

```bash
claude plugin marketplace update min-tokens && claude plugin update min-tokens@min-tokens
```

Start a new session to activate. Verify: the session-start hook output is under 10K chars (`python3 tests/t_gate.py`), and `/min-tokens` reports usage.

## Recommended settings (apply yourself; not set silently)

```jsonc
{
  "env": { "BASH_MAX_OUTPUT_LENGTH": "20000" }  // Bash output past this is saved to a file, only a preview enters context
  // Leave effortLevel at the model default. Raise it for planning and hard debugging,
  // lower it per task for mechanical work. A global "low" economizes on thinking depth, which rule 10 forbids.
  // Do NOT set MAX_THINKING_TOKENS, for the same reason.
}
```

## Model routing (habit, not automation)

| Work | Model | Effort |
|---|---|---|
| Architecture, planning, hard debugging, eval design | Fable 5.1 / Opus 5.5 | high |
| Executing a clear plan, refactors, tests, docs from an outline | Sonnet 5 | medium |
| Mechanical edits, renames, log parsing, format conversion | Haiku 4.5 | low |

Switch only at task boundaries: the prompt cache is per model, so a mid-task switch re-pays the whole context as a cache write.

## Thresholds

Override via env: `MIN_TOKENS_SOFT` (gauge names the action, default 95000), `MIN_TOKENS_CHECKPOINTS` (save checkpoints, default `125000,200000`), `MIN_TOKENS_MIDTURN` (mid-turn save, default 280000, `0` turns it off), `MIN_TOKENS_COMPACT_DROP` (a context fall this large counts as a compaction, default 100000), `MIN_TOKENS_HARD` (gauge full scale, default 150000), `MIN_TOKENS_GAUGE_AT` (gauge appears, default 50000), `MIN_TOKENS_STATE_CAP` (state.md total characters, default 8000), `MIN_TOKENS_STATE_LINE_CAP` (default 300).

Thread record: `MIN_TOKENS_RECOVER_QUIET_S` (seconds idle before a transcript counts as closed, default `300`), `MIN_TOKENS_RECOVER_MIN_BLOCKS` / `MIN_TOKENS_RECOVER_MIN_CHARS` (unsaved prose needed for a thread-end dump, defaults `4` / `2000`), `MIN_TOKENS_RECOVER_MAX_CHARS` (most prose kept per dump, default 400000). `MIN_TOKENS_NO_RECOVER=1` disables it and keeps everything else. Log: `~/.claude/.min-tokens-warned/recover.log`.

## Tests

```bash
python3 tests/t_state.py && python3 tests/t_gate.py && python3 tests/t_checkpoint.py && python3 tests/t_recover.py && python3 tests/t_limit.py && python3 tests/t_guard.py
```

## Guardrails: never economized

Thinking and planning depth, correctness checks, security, input validation, accessibility, deliverable completeness, and any explanation the user asked for. Token economy applies only to process chatter, redundant context, oversized tool results, model overkill, and session lifecycle.
