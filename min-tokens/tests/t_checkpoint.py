#!/usr/bin/env python3
"""Tests for hooks/checkpoint.py: end-of-turn (Stop) and mid-turn (PostToolBatch) save checkpoints."""
import json, os, subprocess, sys, tempfile, time

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "checkpoint.py")
ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1; print(f"  PASS {name}")
    else:
        fail += 1; print(f"  FAIL {name}  <- {extra}")


class Thread:
    def __init__(self, with_state=True):
        self.cfg = tempfile.mkdtemp()
        self.cwd = tempfile.mkdtemp()
        self.state = os.path.join(self.cwd, ".claude", "state.md")
        if with_state:
            os.makedirs(os.path.dirname(self.state))
            open(self.state, "w").write("# STATE\n")
            old = time.time() - 3600
            os.utime(self.state, (old, old))
        time.sleep(0.01)
        self.tp = os.path.join(self.cfg, "t.jsonl")
        open(self.tp, "w").close()

    def stop(self, ctx, active=False, raw=None, args=(), **extra):
        with open(self.tp, "a") as f:
            f.write(json.dumps({"type": "assistant", "message": {"usage": {
                "input_tokens": 1, "cache_read_input_tokens": ctx - 1,
                "cache_creation_input_tokens": 0}}}) + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("MIN_TOKENS_")}
        env["CLAUDE_CONFIG_DIR"] = self.cfg
        payload = raw if raw is not None else json.dumps({
            "session_id": "s1", "transcript_path": self.tp, "cwd": self.cwd,
            "stop_hook_active": active, **extra})
        r = subprocess.run([sys.executable, HOOK, *args], input=payload, capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout) if r.stdout else None

    def batch(self, ctx, **extra):
        out = self.stop(ctx, args=("--batch",), **extra)
        return out and out["hookSpecificOutput"]["additionalContext"]

    def save(self):
        t = time.time() + 1
        os.utime(self.state, (t, t))


def blocks(out):
    return bool(out) and out.get("decision") == "block"


# 1. Below the first checkpoint: silent.
t = Thread()
check("100K is silent", t.stop(100000) is None)

# 2. Crossing 125K with no save since the thread began: block, with the procedure.
out = t.stop(130000)
check("130K unsaved blocks", blocks(out), out)
check("reason names the checkpoint", out and "125K" in out["reason"] and "checkpoint" in out["reason"], out)
check("reason carries the save procedure", out and "PATCH it with Edit" in out["reason"], out)
check("reason says it is not a user request", out and "not a new request from the user" in out["reason"], out)

# 3. The forced continuation (stop_hook_active) never blocks again.
check("stop_hook_active never blocks", t.stop(131000, active=True) is None)

# 4. Same stretch, same checkpoint: never twice.
check("125K fires once per stretch", t.stop(140000) is None)

# 5. Next checkpoint at 200K, still unsaved since: block again.
out = t.stop(205000)
check("200K unsaved blocks", blocks(out) and "200K" in out["reason"], out)

# 6. Compaction (context falls > 100K) re-arms both checkpoints.
check("post-compaction 60K is silent", t.stop(60000) is None)
out = t.stop(130000)
check("125K re-armed after compaction", blocks(out), out)

# 7. A save during the turn that crossed counts: no block.
t = Thread()
t.stop(100000)
t.save()
check("saved in the crossing turn: silent", t.stop(130000) is None)
check("and 125K stays done afterwards", t.stop(140000) is None)

# 8. A single turn that jumps past both checkpoints blocks once, not twice.
t = Thread()
t.stop(60000)
out = t.stop(270000)
check("jump past both blocks once", blocks(out) and "200K" in out["reason"], out)
check("then silent in the same stretch", t.stop(275000) is None)

# 9. No state.md: the project opted out.
t = Thread(with_state=False)
check("no state.md is silent", t.stop(130000) is None)

# 10. Off flag silences it.
t = Thread()
open(os.path.join(t.cfg, ".min-tokens-off"), "w").close()
check("off flag is silent", t.stop(130000) is None)

# 11. Garbage input never traps a turn.
t = Thread()
check("garbage input exits 0 silently", t.stop(130000, raw="not json") is None)

# 12. Mid-turn: one long turn that never ends still gets a save before compaction.
t = Thread()
check("mid-turn 270K is silent", t.batch(270000) is None)
check("subagent tool call is silent", t.batch(285000, agent_id="a1") is None)
out = t.batch(285000)
check("mid-turn 285K asks for a save", out and "280K" in out and "PATCH it with Edit" in out, out)
check("and says to carry on", out and "CARRY ON" in out, out)
check("mid-turn fires once per stretch", t.batch(300000) is None)
check("mid-turn re-arms after a compaction inside the turn", t.batch(60000) is None and bool(t.batch(285000)))

# 13. A recent save holds the mid-turn note back until 40K more context has built up.
t = Thread()
t.batch(250000)
t.save()
check("saved at 265K: silent at 285K", t.batch(265000) is None and t.batch(285000) is None)
check("asks again 40K later", bool(t.batch(306000)))

# 14. A save the Stop hook has just forced is not asked for twice.
t = Thread()
check("Stop blocks at 285K", blocks(t.stop(285000)))
check("no mid-turn note during that forced save", t.batch(286000) is None)

# 15. The mid-turn save satisfies the end-of-turn checkpoint.
t = Thread()
t.batch(285000)
t.save()
check("Stop is silent after a mid-turn save", t.stop(295000) is None)

# 16. Projects without a state.md are exempt mid-turn too.
check("mid-turn: no state.md is silent", Thread(with_state=False).batch(285000) is None)

print(f"\n{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
