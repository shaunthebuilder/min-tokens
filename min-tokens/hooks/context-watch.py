#!/usr/bin/env python3
"""min-tokens UserPromptSubmit hook.

Three jobs, all fail-silent (exit 0 — a hook must never block a session):
  1. Answer /min-tokens, /min-tokens debt, off, on locally and BLOCK the
     prompt (decision:"block") so the model never runs — zero model tokens.
     /min-tokens save passes through: it needs the model to summarize the convo.
  2. No ceiling job any more. Prompts are never held. The user-facing gauge is
     gauge.py --stop; the save checkpoint moved to checkpoint.py (Stop hook) in
     v6.1, because a backstop that fires on the NEXT prompt never ran in 69 of
     173 unsaved threads, and was skipped by the model in 64 more.
  3. /save (and /min-tokens save) is answered as additionalContext: the model
     still has to write state.md, but the hook hands it the cheap procedure.

     Why no prompt blocking (do not re-add the go/save/new gate):
       - A blocked prompt never enters the transcript, so it vanished from the
         conversation history the user scrolls back through. Every message past
         95K was missing from history.
       - The gate's premise was "only decision:block renders to the user". That
         was wrong: the Stop hook's systemMessage renders too, without eating
         the prompt.
     Why not the older AskUserQuestion ladder either (do not re-add it):
       - Plain stdout from this hook is additionalContext: it reaches the MODEL,
         not the user, and the model may silently not relay it. Measured:
         session 6d58f1be printed its hard-ceiling warning and ran on to 404K.
       - Sampling happens once per USER PROMPT. The same session jumped 61K ->
         390K inside ONE turn. Any design whose fire condition is a WINDOW
         (75K-100K) can be skipped entirely. The end-of-reply gauge is a FLOOR:
         it fires after every reply past GATE_AT, never skipped.
       - AskUserQuestion costs ~15K token-equivalents per fire (two model turns
         re-reading the whole context) EVEN IF the user declines.

     One exception (limit_stop): a big thread that stopped on the usage limit
     never idle-compacts, so after the 1h cache TTL the next prompt reloads the
     whole context cold (measured: 310K written on a one-line "continue"). That
     prompt is blocked with a /compact-first reason, which quotes it back.

Command interception mirrors caveman-stats: match the RAW typed slash text
(including the plugin-namespaced `/min-tokens:min-tokens` form). If Claude Code
expands the skill before this hook sees the prompt, the match simply misses and
the SKILL.md answers instead — same behavior as before, never worse.
"""
import sys, os, re, json, subprocess, time, datetime

GATE_AT = int(os.environ.get("MIN_TOKENS_SOFT", "95000"))
HARD = int(os.environ.get("MIN_TOKENS_HARD", "150000"))
STATE_CAP = int(os.environ.get("MIN_TOKENS_STATE_CAP", "8000"))
AUTO_AT = int(os.environ.get("MIN_TOKENS_AUTO", "125000"))
LIMIT_IDLE = 55 * 60  # the 1h cache TTL, less a margin
LIMIT_RE = re.compile(r"^You've (hit|reached) your .*limit")

PLUGIN_ROOT = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
OFF_FLAG = os.path.join(CONFIG_DIR, ".min-tokens-off")
WARN_DIR = os.path.join(CONFIG_DIR, ".min-tokens-warned")

# /min-tokens [arg]  or  /min-tokens:min-tokens [arg]
CMD_RE = re.compile(r"^/min-tokens(?::min-tokens)?(?:\s+(\S+))?\s*$", re.IGNORECASE)

# `/save` is the shortcut for `/min-tokens save`; both land in handle_save().
# /save, the namespaced command form /min-tokens:save, and /min-tokens save.
SAVE_RE = re.compile(r"^/(?:save|min-tokens:save|min-tokens(?::min-tokens)?\s+save)\s*$",
                     re.IGNORECASE)
# commands/save.md carries this literal, so we still recognize the request when
# Claude Code expands the command file before this hook sees the prompt.
SAVE_MARK = "min-tokens:save-command"


# On UserPromptSubmit, Claude Code parses stdout as JSON if it can and treats it
# as context text otherwise. Plain text mixed into JSON output turns the JSON
# into inert text (the block silently stops working), so nothing may print
# after block() has fired. This flag is the guard; never remove it.
_blocked = False


def block(reason):
    global _blocked
    _blocked = True
    sys.stdout.write(json.dumps({"decision": "block", "reason": reason.strip()}))


def style_reminder_text():
    """The three load-bearing response laws, re-injected next to the user's message.

    session-start.sh prints the full contract once, at token zero; by the tenth
    turn it sits tens of thousands of tokens back. This is the part that decays.
    """
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "style-reminder.md")) as f:
            return f.read().strip()
    except Exception:
        return ""


def status_reason(transcript_path):
    scripts = os.path.join(PLUGIN_ROOT, "scripts")
    out = []
    for name, extra in (("context-size.py", [transcript_path] if transcript_path else []), ("usage-report.py", ["--days", "7"])):
        p = os.path.join(scripts, name)
        try:
            r = subprocess.run([sys.executable, p, *extra], capture_output=True,
                               text=True, timeout=5)
            out.append((r.stdout or r.stderr).strip())
        except Exception:
            out.append(f"({name} unavailable)")
    # The state.md budget has never been visible to anyone — not the user, and not
    # the model, which was being asked to enforce a cap on a number it never saw.
    # Zero model tokens: this whole block is computed in the hook.
    try:
        n = os.path.getsize(os.path.join(os.getcwd(), ".claude", "state.md"))
        out.append(f"state.md: {n/1000:.1f}K chars ({100*n//STATE_CAP}% of the "
                   f"{STATE_CAP//1000}K cap)" + ("  — over cap: run the state tool `fix`" if n > STATE_CAP else ""))
    except OSError:
        pass
    out.append("Highest-value action: if context is over the ceiling, run /save, then /compact to "
               "trim it in place (the thread's history stays); if an expensive model is doing "
               "routine work, switch to Sonnet; else nothing.")
    return "\n".join(x for x in out if x)


def debt_reason():
    """The `min:` marker ledger. Mechanical grep-and-group, so the hook does it
    and the model never runs — Rule 9's markers become readable for 0 tokens."""
    try:
        r = subprocess.run([sys.executable, os.path.join(PLUGIN_ROOT, "scripts", "debt.py"),
                            os.getcwd()], capture_output=True, text=True, timeout=15)
        return (r.stdout or r.stderr).strip() or "debt ledger: no output."
    except Exception:
        return "debt ledger unavailable (scripts/debt.py did not run)."


def handle_command(arg, transcript_path):
    """Return True if this prompt was a min-tokens command we fully handled."""
    if arg is None:
        block(status_reason(transcript_path))
    elif arg.lower() == "debt":
        block(debt_reason())
    elif arg.lower() == "off":
        try:
            open(OFF_FLAG, "w").close()
        except Exception:
            pass
        block("min-tokens off — session-start injection disabled from next session. "
              "Stop applying the rules now. Re-enable: /min-tokens on")
    elif arg.lower() == "on":
        try:
            os.path.exists(OFF_FLAG) and os.remove(OFF_FLAG)
        except Exception:
            pass
        block("min-tokens on — rules resume next session.")
    else:
        return False  # 'save' and anything else pass through to the skill/model
    return True


def _prune():
    """Drop markers older than 7d. Never raises."""
    try:
        os.makedirs(WARN_DIR, exist_ok=True)
        now = time.time()
        for f in os.listdir(WARN_DIR):
            p = os.path.join(WARN_DIR, f)
            if now - os.path.getmtime(p) > 604800:
                os.remove(p)
    except Exception:
        pass


def recovered_notice(session_id):
    """One line, once, if recover.py rewrote state.md after this session started.

    SessionStart reads state.md in ~5s; the detached recovery lands tens of
    seconds later, so without this the thread runs on the stale copy it already
    read and the rewrite is invisible to it.
    """
    try:
        flag = os.path.join(WARN_DIR, f"{session_id or 'unknown'}-recovered")
        if not os.path.exists(flag):
            return ""
        os.remove(flag)
        return ("An earlier thread's unsaved prose was saved to .claude/threads/ after this "
                "session started, and state.md's Unverified section now points at it. Grep "
                "that file before re-deriving past work.")
    except Exception:
        return ""


def last_assistant_usage(path):
    # min: read only the tail (~200KB) — the last assistant turn is always near EOF; avoids O(file) on 600K-token sessions.
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 200_000))
        lines = f.read().decode("utf-8", "replace").splitlines()
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("type") == "assistant":
            u = (rec.get("message") or {}).get("usage")
            if u:
                return u
    return None


def is_limit_msg(rec):
    """The synthetic "You've hit your 5-hour limit" reply. Older builds lack apiError."""
    m = rec.get("message") or {}
    if m.get("model") != "<synthetic>":
        return False
    if rec.get("apiError") == "usage_limit_reached":
        return True
    c = m.get("content")
    t = c if isinstance(c, str) else "".join(
        b.get("text", "") for b in c or [] if isinstance(b, dict))
    return bool(LIMIT_RE.match(t))


def limit_stop(path, now=None):
    """(ctx, idle_seconds) if the thread's last reply is the usage-limit message, else None.

    ctx comes from the last real reply: the synthetic one carries all-zero usage.
    A compact_boundary after it means the user already compacted: None.
    """
    # min: same 200KB tail as last_assistant_usage; a limit stop followed by >200KB
    # of notifications reads as no stop (fail open). Measured case: 48KB.
    with open(path, "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 200_000))
        lines = f.read().decode("utf-8", "replace").splitlines()
    hit = None
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("type") == "system" and rec.get("subtype") == "compact_boundary":
            return None
        if rec.get("type") != "assistant":
            continue
        if hit is None:
            if not is_limit_msg(rec):
                return None
            hit = rec.get("timestamp") or ""
            continue
        if (rec.get("message") or {}).get("model") == "<synthetic>":
            continue
        u = (rec.get("message") or {}).get("usage") or {}
        ctx = (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
               + u.get("cache_creation_input_tokens", 0))
        t = datetime.datetime.fromisoformat(hit.replace("Z", "+00:00")).timestamp()
        return ctx, (now or time.time()) - t
    return None


def limit_block(tp, prompt, now=None):
    """Block a prompt that would cold-reload a big limit-stopped thread. True if blocked."""
    if not tp or prompt.startswith("/") or not os.path.exists(tp):
        return False  # never block /compact or any other command
    hit = limit_stop(tp, now)
    if not hit or hit[0] <= AUTO_AT or hit[1] <= LIMIT_IDLE:
        return False
    ctx, idle = hit
    quoted = prompt if len(prompt) <= 300 else prompt[:300] + "…"
    block(f"Not sent. This thread is at {ctx // 1000}K tokens and stopped on the usage limit "
          f"{int(idle // 3600)}h {int(idle % 3600 // 60)}m ago, so it never compacted and its "
          f"cache has expired: this message would reload all {ctx // 1000}K cold. Type /compact "
          f"first, then send it again.\n\nYour message: {quoted}")
    return True


# The save instruction is spelled out here, not left to the model, because an
# unguided save turn is the single most expensive thing this plugin can trigger:
# re-emitting a 30KB state.md is ~9K OUTPUT tokens, billed 5-10x input. Patching
# costs a fraction of that and keeps the file just as useful.
SAVE_HOWTO = ("Save state. If you have not read `.claude/state.md` this session, Read it once. "
              "PATCH it with Edit, never re-emit it whole: overwrite `## Now` and `## Next` with "
              "where things stand, add each durable fact as ONE line (conclusion first, under 300 "
              "chars) under Decisions, Rejected, Gotchas, Unverified or Map, and delete entries "
              "that are no longer true. Session detail and evidence do not go in state.md. Then "
              "run `python3 \"" + os.path.join(PLUGIN_ROOT, "hooks", "state_tool.py") + "\" fix` "
              "(it moves overflow verbatim to .claude/log.md; on an old-format file run `migrate` "
              "and rewrite to the schema it prints). Confirm in ONE line: no summary of what you "
              "wrote, no file echo, no commentary.")


def is_save_request(prompt):
    return bool(SAVE_RE.match(prompt)) or SAVE_MARK in prompt


def handle_save(sid, ctx):
    """`/save` — shortcut for `/min-tokens save`."""
    print("[/save] " + SAVE_HOWTO)


def read_ctx(tp):
    """Current context size in tokens, or 0 if it can't be read. Never raises."""
    try:
        if tp and os.path.exists(tp):
            u = last_assistant_usage(tp)
            if u:
                return (u.get("input_tokens", 0)
                        + u.get("cache_read_input_tokens", 0)
                        + u.get("cache_creation_input_tokens", 0))
    except Exception:
        pass
    return 0


def main():
    data = json.loads(sys.stdin.read().lstrip("﻿"))
    tp = data.get("transcript_path")
    sid = data.get("session_id")
    prompt = (data.get("prompt") or "").strip()

    m = CMD_RE.match(prompt)
    if m and handle_command(m.group(1), tp):
        return  # command handled + blocked; skip the backstop

    # Before the OFF check: an explicit save is always honored.
    if is_save_request(prompt):
        handle_save(sid, read_ctx(tp))
        return

    if os.path.exists(OFF_FLAG):
        return

    if limit_block(tp, prompt):
        return

    _prune()  # checkpoint.py's per-thread records live in WARN_DIR too
    context = [recovered_notice(sid)]
    context.append(style_reminder_text())
    context = "\n\n".join(x for x in context if x)
    if context:
        print(context)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # a hook must never block a session
