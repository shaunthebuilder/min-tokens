#!/usr/bin/env python3
"""min-tokens save checkpoints: end of turn (Stop hook) and mid-turn (PostToolBatch hook, --batch).

End of turn: when a turn ends past a checkpoint (125K, 200K) and .claude/state.md has not
been written since the thread crossed it, this returns decision:"block" with the
save procedure as the reason. The turn cannot finish until the model has saved.

Why Stop and not UserPromptSubmit (measured over 30 days to 2026-11-30, 320
threads past 125K in projects with a state.md, 173 of them never saved):
  - 69 never got another user message after crossing 125K, so a backstop that
    fires on the NEXT prompt never ran. Stop fires at the end of the turn that
    crossed, whether or not the user comes back.
  - 64 saw the old backstop and did not save: it was context text the model
    could skip. A Stop block forces one more step whose only job is the save.

Checkpoints re-arm after each compaction (context falls by more than DROP), so a
thread that compacts three times saves in every stretch, not only the first.

Mid-turn: a long turn can run from below 125K into compaction without ever
ending, so Stop never fires (41% of 108 compactions, replayed 2026-12-03). Past
280K, with 40K or more of context added since the last save, --batch adds a note
asking for a save before the next model request. It is a note, not a block: a
PostToolBatch block can end the turn. Subagent tool calls are ignored.

Loop guard: when stop_hook_active is set, this turn is already the continuation
a Stop hook forced. Never block twice in a row. Fail-silent: any error prints
nothing and exits 0, so a broken hook can never trap a turn.
"""
import sys, os, json, time

CONFIG_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
OFF_FLAG = os.path.join(CONFIG_DIR, ".min-tokens-off")
WARN_DIR = os.path.join(CONFIG_DIR, ".min-tokens-warned")
LEVELS = sorted(int(x) for x in os.environ.get("MIN_TOKENS_CHECKPOINTS", "125000,200000").split(",") if x.strip())
DROP = int(os.environ.get("MIN_TOKENS_COMPACT_DROP", "100000"))
MID = int(os.environ.get("MIN_TOKENS_MIDTURN", "280000"))  # 0 turns it off
MID_GAP = 40000  # context added since the last save that makes another one worth it
HERE = os.path.dirname(os.path.abspath(__file__))


def save_howto():
    """The one save procedure, read from context-watch.py so the two cannot drift."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("mt_context_watch", os.path.join(HERE, "context-watch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.SAVE_HOWTO


def ctx_tokens(path):
    # min: tail-read ~200KB, same bound as gauge.py; the last assistant turn is near EOF.
    with open(path, "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 200_000))
        lines = f.read().decode("utf-8", "replace").splitlines()
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("type") == "assistant" and not rec.get("isSidechain"):
            u = (rec.get("message") or {}).get("usage")
            if u:
                return (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                        + u.get("cache_creation_input_tokens", 0))
    return None


def birth(path):
    st = os.stat(path)
    return getattr(st, "st_birthtime", None) or st.st_mtime


def thread(data):
    """(ctx, state.md mtime, record, record path), or None if this thread is exempt."""
    tp = data.get("transcript_path")
    cwd = data.get("cwd") or os.getcwd()
    sid = data.get("session_id") or "unknown"
    state = os.path.join(cwd, ".claude", "state.md")
    if not tp or not os.path.exists(tp) or not os.path.isfile(state):
        return None  # a project without state.md has opted out
    ctx = ctx_tokens(tp)
    if ctx is None:
        return None

    os.makedirs(WARN_DIR, exist_ok=True)
    rec_path = os.path.join(WARN_DIR, f"{sid}-ckpt.json")
    try:
        rec = json.load(open(rec_path))
    except Exception:
        rec = {"last_ctx": 0, "done": [], "last_stop": birth(tp)}

    if ctx < rec.get("last_ctx", 0) - DROP:
        rec.update(done=[], mid=False, save_ctx=0)  # compacted: a new stretch, every checkpoint re-arms
    # min: any write to state.md counts as this thread's save, including another thread's.
    mtime = os.path.getmtime(state)
    if mtime > rec.get("mtime", rec["last_stop"]):
        rec.update(mtime=mtime, save_ctx=ctx)
    rec["last_ctx"] = ctx
    return ctx, mtime, rec, rec_path


def store(rec, rec_path):
    with open(rec_path, "w") as f:
        json.dump(rec, f)


def decide(data, now=None):
    """Stop: return the block reason, or None. Updates the per-thread record either way."""
    now = now or time.time()
    if data.get("stop_hook_active"):
        return None
    t = thread(data)
    if not t:
        return None
    ctx, mtime, rec, rec_path = t
    reached = [l for l in LEVELS if ctx >= l]
    pending = [l for l in reached if l not in rec["done"]]
    saved = mtime > rec.get("last_stop", 0)

    reason = None
    if pending and not saved:
        reason = ("[min-tokens checkpoint] Context is past " + str(max(pending) // 1000) +
                  "K and .claude/state.md has not been saved since. This is the plugin's "
                  "end-of-turn checkpoint, not a new request from the user. " + save_howto())
        rec["save_ctx"] = ctx  # the forced save is under way: no mid-turn note on top of it
    rec["done"] = sorted(set(rec["done"]) | set(reached))
    rec["last_stop"] = now
    store(rec, rec_path)
    return reason


def midturn(data):
    """PostToolBatch: return the note that asks for a mid-turn save, or None."""
    if not MID or data.get("agent_id"):
        return None  # a subagent's tool call: the save is the main thread's job
    t = thread(data)
    if not t:
        return None
    ctx, _, rec, rec_path = t
    note = None
    if ctx >= MID and not rec.get("mid") and ctx - rec.get("save_ctx", 0) >= MID_GAP:
        rec.update(mid=True, save_ctx=ctx)
        note = ("[min-tokens checkpoint, mid-turn] Context is past " + str(MID // 1000) + "K and will "
                "compact soon, possibly before this turn ends. This is the plugin's checkpoint, not a new "
                "request from the user. Save now, then CARRY ON with the task in this same turn: do not "
                "stop or hand back after the save. " + save_howto())
    store(rec, rec_path)
    return note


def main():
    if os.environ.get("MIN_TOKENS_CHILD") or os.path.exists(OFF_FLAG):
        return
    data = json.loads(sys.stdin.read().lstrip("﻿"))
    if "--batch" in sys.argv:
        note = midturn(data)
        if note:
            sys.stdout.write(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PostToolBatch", "additionalContext": note}}))
        return
    reason = decide(data)
    if reason:
        sys.stdout.write(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # a Stop hook must never trap a turn
