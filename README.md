# min-tokens

A plugin for [Claude Code](https://claude.com/claude-code) that cuts token spend **without any regression in reasoning, planning, creativity, or deliverable quality**.

One always-on rules block, a delegation guard that caps what subagents can spend, a zero-token context gauge, save checkpoints at the end of a turn and in the middle of a long one, a verbatim record of every thread's prose, and a single `/min-tokens` control surface.

## Download

**[min-tokens-7.0.0.zip](min-tokens-7.0.0.zip)** (v7.0.0, current build). It holds the same files as the [`min-tokens/`](min-tokens/) folder.

Full documentation, including what changed in each release and every threshold you can tune, is in [`min-tokens/README.md`](min-tokens/README.md).

## What it does (zero touch)

- **Delegation guard (v7).** Hooks cap subagents by script, not by asking. Every agent runs on Haiku, Sonnet at medium effort, or Opus at low effort. Every brief states its task, stop rule, return format and tool-call budget. Each message has a $3 agent ceiling, checked before an agent starts. Inside an agent, tool calls and context are capped. A watchdog and a dead-man's switch raise an alarm if the guard ever fails to run. The main thread's thinking is never capped. Three typed agents (`min-tokens:scout`, `researcher`, `builder`) start lighter and carry native turn limits. Replayed on a real prompt that spent $44 on nine agents, per-agent caps alone bring it to $9. See [`min-tokens/README.md`](min-tokens/README.md).
- **Session-start rules** (`hooks/rules.md`, about 1K tokens). The cost model first, so the model can reason about what a token in context costs, then eleven rules: two output registers, surgical reads, capped command output, fewer turns, text before screenshots, the `state.md` protocol, the context budget, model fit, the build-lazy ladder, a never-economize guardrail, and delegation for value.
- **The response contract** (`hooks/style.md`, about 0.8K tokens). How replies are written: answer first, only what changes the reader's next move, one kind of content per block, plain and precise, say who does what, and every fact carrying its consequence. A one-line reminder rides along with each prompt.
- **Context gauge.** The status line, and a bar under every reply from 50K, show context size. Claude Code renders both, so they cost zero tokens. Your prompts are never held.
- **Save checkpoints.** Past 125K and again past 200K, a turn can't finish until `.claude/state.md` has been saved since the line was crossed. Past 280K in the middle of a long turn, the model is asked to save and carry on. Both re-arm after every compaction.
- **A budgeted state file.** `state.md` has fixed sections and an 8,000-character cap. A script (`hooks/state_tool.py`) enforces it with no model call, moving history to an append-only `.claude/log.md`.
- **Verbatim thread record.** Before every compaction, and at the next thread start for a thread that ended unsaved, the thread's prose (prompts and replies, no tool output) is appended to `.claude/threads/`. No model call, so nothing gets summarized away.
- **`/min-tokens`**, **`/min-tokens debt`**, **`/min-tokens off` / `on`**: status, the ledger of deliberate `min:` shortcuts, and a kill switch. The hook answers all three with zero model tokens.
- **`/save`**: patches `state.md` so the next session reads it instead of re-exploring the codebase.

Long threads are no longer cut short. Claude Code compacts a thread in place while it sits idle and keeps the visible history, so the plugin doesn't tell you to start a new thread.

## Install

Clone this repo, then point Claude Code at the plugin folder:

```bash
git clone https://github.com/shaunthebuilder/min-tokens.git
claude plugin marketplace add "$PWD/min-tokens/min-tokens"
claude plugin install min-tokens@min-tokens
```

Start a new session to activate it. To update later, pull the repo and run:

```bash
claude plugin marketplace update min-tokens && claude plugin update min-tokens@min-tokens
```

## Why

An analysis of 265MB of real transcripts (112 sessions, about 16K assistant calls) found that about 97% of weighted spend went to the two most expensive model tiers for work a cheaper model handles identically, and that re-reading cached context alone made up about 47% of cost. min-tokens targets those levers (model choice, context lifecycle, tool-result hygiene, turn count and chatter) and nothing else.

## Guardrails: never economized

Thinking and planning depth, correctness checks, security, input validation, accessibility, deliverable completeness, and any explanation the user asked for.

## Background reading

- [Whitepaper](whitepaper.html): the original intent and design, written for v2. The reasoning still holds; the feature list is out of date.
- [Quickstart](quickstart.html): a one-page, non-technical guide to living with the plugin.

## License

[MIT](LICENSE)
