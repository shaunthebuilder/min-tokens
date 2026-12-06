---
description: Save/update .claude/state.md (same as /min-tokens save)
disable-model-invocation: true
---

<!-- min-tokens:save-command -->

Run the `/min-tokens save` procedure (`skills/min-tokens/SKILL.md`). Do NOT read the
skill file if the hook already injected the procedure into this turn.

1. If you have not read `.claude/state.md` this session, `Read` it once.
2. PATCH it with `Edit`, never re-emit it whole: overwrite `## Now` and `## Next`,
   add each durable fact as one line (conclusion first, under 300 chars), delete
   entries that are no longer true. No dated session notes, no evidence.
3. Run `python3 "${CLAUDE_PLUGIN_ROOT}/hooks/state_tool.py" fix` (old-format file:
   `migrate` first, then rewrite to the schema it prints).
4. Confirm in ONE line. No summary, no diff, no file echo.
