#!/usr/bin/env python3
"""Tests for the context ceiling: context-watch.py (prompt side) and gauge.py
--stop (the user-facing end-of-reply warning). Run: python3 t_gate.py"""
import json, os, subprocess, sys, tempfile, shutil

HOOK = os.environ.get("HOOK") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "context-watch.py")
GAUGE = os.path.join(os.path.dirname(HOOK), "gauge.py")
fails = []


def transcript(cfg, sid, ctx):
    tp = os.path.join(cfg, f"{sid}.jsonl")
    with open(tp, "w") as f:
        f.write(json.dumps({"type": "assistant", "message": {"usage": {
            "input_tokens": ctx, "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0}}}) + "\n")
    return tp


def run(prompt, ctx, sid="s1", cfg=None, env_extra=None):
    """Feed the hook one prompt at a given context size. Returns (stdout, cfgdir)."""
    cfg = cfg or tempfile.mkdtemp()
    tp = transcript(cfg, sid, ctx)
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIN_TOKENS_")}
    env["CLAUDE_CONFIG_DIR"] = cfg
    env.update(env_extra or {})
    payload = json.dumps({"prompt": prompt, "transcript_path": tp, "session_id": sid})
    r = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True,
                       text=True, env=env)
    assert r.returncode == 0, f"nonzero exit: {r.stderr}"
    return r.stdout, cfg


def stop(ctx):
    """Run the Stop-hook gauge at a given context size. Returns its systemMessage or None."""
    cfg = tempfile.mkdtemp()
    tp = transcript(cfg, "s1", ctx)
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIN_TOKENS_")}
    env["CLAUDE_CONFIG_DIR"] = cfg
    r = subprocess.run([sys.executable, GAUGE, "--stop"], input=json.dumps({"transcript_path": tp}),
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, f"nonzero exit: {r.stderr}"
    try:
        return json.loads(r.stdout).get("systemMessage")
    except Exception:
        return None


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  <- {detail}"))
    if not cond:
        fails.append(name)


REMINDER = open(os.path.join(os.path.dirname(HOOK), "style-reminder.md")).read().strip()


def quiet(out):
    """Silent apart from the per-turn response-contract reminder, which is every turn."""
    return out.strip() == REMINDER


def blocked(out):
    try:
        d = json.loads(out)
        return d.get("decision") == "block" and d.get("reason") or None
    except Exception:
        return None


# 1. The prompt hook never warns the user and never holds a prompt, at any size.
for ctx in (50000, 96000, 155000):
    out, cfg = run("do the thing", ctx)
    check(f"{ctx // 1000}K prompt is not blocked", blocked(out) is None, repr(out))
    check(f"{ctx // 1000}K sends the user nothing", "systemMessage" not in out, repr(out))
    if ctx < 125000:
        check(f"{ctx // 1000}K is quiet to the model", quiet(out), repr(out))
    check(f"{ctx // 1000}K writes no stash", not os.path.exists(
        os.path.join(cfg, ".min-tokens-warned", "s1-gate.json")))

# 2. Bare "go"/"save"/"new" are ordinary prompts.
for w in ("go", "save", "new"):
    out, _ = run(w, 96000)
    check(f"bare {w!r} passes through", quiet(out), out)

# 3. v6.1: the save checkpoint moved to the Stop hook (tests/t_checkpoint.py).
# The prompt hook carries no backstop at any size.
out, cfg = run("work", 130000)
check("130K not blocked", blocked(out) is None, out)
check("130K carries no backstop", "backstop" not in out and "checkpoint" not in out, out)
check("130K keeps the style reminder", "RESPONSE CONTRACT" in out, out)

# 4. /save still hands the model the save procedure.
out, cfg = run("/save", 130000)
check("/save returns the procedure", "PATCH it with Edit" in out, out)

# 5. /min-tokens off silences the prompt hook.
out, cfg = run("q", 130000)
open(os.path.join(cfg, ".min-tokens-off"), "w").close()
out, _ = run("q2", 130000, sid="s2", cfg=cfg)
check("off-flag silences hook", out == "", repr(out))

# 6. /min-tokens commands are still answered locally.
out, _ = run("/min-tokens on", 96000)
r = blocked(out)
check("/min-tokens on still answered", r is not None and "min-tokens on" in r, r)

# 7. Garbage / missing transcript never blocks the session.
r = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True)
check("garbage input exits 0 silently", r.returncode == 0 and r.stdout == "", r.stdout)
r = subprocess.run([sys.executable, HOOK], input=json.dumps({"prompt": "hi"}),
                   capture_output=True, text=True,
                   env=dict(os.environ, CLAUDE_CONFIG_DIR=tempfile.mkdtemp()))
check("missing transcript exits 0 silently", r.returncode == 0 and quiet(r.stdout), r.stdout)

# 8. The user-facing warning lives at the END of the reply (Stop hook).
check("gauge silent below 50K", stop(40000) is None)
m = stop(70000)
check("gauge shows bar 50K-95K without nagging", m and "▓" in m and "/save" not in m, m)
m = stop(96000)
check("gauge past 95K is the bar only", m and "96K" in m and "new thread" not in m, m)
m = stop(155000)
check("gauge past 150K points at in-place compaction, never a new thread",
      m and "compacts in place" in m and "new thread" not in m, m)

# 9. /save works below and past the ceiling.
out, _ = run("/save", 40000)
check("/save under ceiling instructs patch", "PATCH" in out and "state_tool.py" in out, out)
check("/save under ceiling is not a block", blocked(out) is None, out)
check("/save never suggests a new thread or clearing", "new thread" not in out and "/clear" not in out, out)
out, _ = run("/save", 96000)
check("/save past ceiling not blocked", blocked(out) is None and "PATCH" in out, out)

# 10. /min-tokens save takes the same path (no skill round-trip needed).
out, _ = run("/min-tokens save", 40000)
check("/min-tokens save handled by hook", "PATCH" in out, out)

# 11. An expanded commands/save.md is recognized by its marker.
out, _ = run("<!-- min-tokens:save-command -->\nRun the save procedure.", 96000)
check("expanded save command recognized", blocked(out) is None and "PATCH" in out, out)

# 12. /save still works with the off-flag set (explicit user request wins).
out, cfg = run("q", 40000)
open(os.path.join(cfg, ".min-tokens-off"), "w").close()
out, _ = run("/save", 40000, cfg=cfg)
check("/save works while off", "PATCH" in out, out)

# 13. /save with no transcript still saves rather than crashing.
r = subprocess.run([sys.executable, HOOK], input=json.dumps({"prompt": "/save"}),
                   capture_output=True, text=True)
check("/save without transcript still instructs", r.returncode == 0 and "PATCH" in r.stdout, r.stdout)

# 13b. Every spelling of the command reaches handle_save.
for form in ("/save", "/SAVE", "  /save  ", "/min-tokens:save", "/min-tokens save",
             "/min-tokens:min-tokens save"):
    out, _ = run(form, 96000)
    check(f"{form.strip()!r} handled as save", blocked(out) is None and "PATCH" in out, out)

# 14. "save the file" is a normal prompt, not the command.
out, _ = run("save the config file", 40000)
check("'save the ...' is not /save", quiet(out), repr(out))

# 15. The response contract reaches the model at session start.
# Asserts on the HOOK'S OUTPUT, not on the file existing: with style.md present
# but the session-start.sh edit lost, a file check passes, nothing goes to
# stderr, and the contract is silently absent. That is the likelier failure.
HOOKS = os.path.dirname(HOOK)
out = subprocess.run(["bash", os.path.join(HOOKS, "session-start.sh")], input="{}",
                     capture_output=True, text=True,
                     env=dict(os.environ, CLAUDE_CONFIG_DIR=tempfile.mkdtemp(),
                              MIN_TOKENS_NO_RECOVER="1")).stdout
check("style.md reaches the model", "RESPONSE CONTRACT" in out, out[-200:])

# 15b. ...and fits under the harness cap. Claude Code 2.1.x persists hook output
# over 10,000 chars to a file and shows the model only the first 2,000, so test 15
# kept passing for all of v4 while rules 3-11 and the contract were never seen.
# Measured with a state.md present, since its pointer line prints first.
proj = tempfile.mkdtemp()
os.makedirs(os.path.join(proj, ".claude"))
open(os.path.join(proj, ".claude", "state.md"), "w").write("# STATE x (updated 2026-01-01)\n" + "x" * 99999)
out = subprocess.run(["bash", os.path.join(HOOKS, "session-start.sh")], input="{}", cwd=proj,
                     capture_output=True, text=True,
                     env=dict(os.environ, CLAUDE_CONFIG_DIR=tempfile.mkdtemp(),
                              MIN_TOKENS_NO_RECOVER="1")).stdout
check("session-start output under the 10K hook cap (9,500 budget)", len(out) < 9500, len(out))
check("state pointer prints first, with its size", out.startswith("PRIOR SESSION STATE") and "100K chars" in out,
      out[:160])

# 16. The per-turn reminder reaches the model.
out, _ = run("normal turn", 40000)
check("per-turn reminder reaching the model", "RESPONSE CONTRACT" in out, out)

# 17. The recovered notice reaches the model.
cfg = tempfile.mkdtemp()
os.makedirs(os.path.join(cfg, ".min-tokens-warned"))
open(os.path.join(cfg, ".min-tokens-warned", "s1-recovered"), "w").close()
out, _ = run("hi", 40000, cfg=cfg)
check("recovered notice delivered", ".claude/threads/" in out, out)

# 20. v6: session start names the state tool, auto-fixes a v6 file, flags a legacy one.
proj = tempfile.mkdtemp()
os.makedirs(os.path.join(proj, ".claude"))
open(os.path.join(proj, ".claude", "state.md"), "w").write("# old\n## 2026-01-01 diary\nDIARY\n")
o1 = subprocess.run(["bash", os.path.join(HOOKS, "session-start.sh")], input="{}", cwd=proj,
                    capture_output=True, text=True,
                    env=dict(os.environ, CLAUDE_CONFIG_DIR=tempfile.mkdtemp(), MIN_TOKENS_NO_RECOVER="1")).stdout
check("session start names the state tool", "state_tool.py" in o1 and "migrate" in o1, o1[:300])
check("legacy state.md is called out and left untouched", "old diary format" in o1
      and "DIARY" in open(os.path.join(proj, ".claude", "state.md")).read(), o1[:300])
proj = tempfile.mkdtemp()
os.makedirs(os.path.join(proj, ".claude"))
sp = os.path.join(proj, ".claude", "state.md")
open(sp, "w").write("# STATE: x (updated 2026-01-01)\n<!-- state v6 -->\n## Goal\ng\n## Now\nn\n## Next\nx\n"
                    "## 2026-01-01 diary\nDIARY\n")
o2 = subprocess.run(["bash", os.path.join(HOOKS, "session-start.sh")], input="{}", cwd=proj,
                    capture_output=True, text=True,
                    env=dict(os.environ, CLAUDE_CONFIG_DIR=tempfile.mkdtemp(), MIN_TOKENS_NO_RECOVER="1")).stdout
check("v6 state.md is auto-fixed at session start", "DIARY" not in open(sp).read()
      and "DIARY" in open(os.path.join(proj, ".claude", "log.md")).read())
check("log.md is pointed at, grep only", "log.md" in o2 and "grep" in o2, o2[:300])
pc = subprocess.run(["bash", os.path.join(HOOKS, "pre-compact.sh")], input="{}", capture_output=True, text=True,
                    env=dict(os.environ, CLAUDE_CONFIG_DIR=tempfile.mkdtemp()))
check("pre-compact prints summary instructions and exits 0",
      pc.returncode == 0 and "verbatim" in pc.stdout and "rejected approach" in pc.stdout, pc.stdout[:200])
check("no hook text tells the model to start a new thread",
      not any("start a new thread" in open(os.path.join(HOOKS, f)).read().replace("Never suggest clearing the thread or starting a new one", "")
              .replace('No "start a new thread" advice', "").replace("starts a new thread", "")
              for f in ("rules.md", "style.md", "gauge.py", "context-watch.py", "session-start.sh")))

print("\n" + ("ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}"))
sys.exit(1 if fails else 0)
