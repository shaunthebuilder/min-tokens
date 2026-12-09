#!/usr/bin/env python3
"""The v7 delegation guard (hooks/guard.py) and the dead-man's switch (scripts/deadman.py).

Synthetic cases always run. The replays run only where the real transcripts exist: the
2026-12-09 burnt prompt (Local AI 8a409000, 9 subagents, ~$52 at API prices) and two
earlier agent-heavy Local AI threads. Each replay feeds a real subagent transcript to the
guard one tool call at a time, in order, and checks where the guard would have stopped it.
Run: python3 tests/t_guard.py"""
import glob, importlib.util, json, os, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUARD, DEADMAN = os.path.join(HERE, "hooks", "guard.py"), os.path.join(HERE, "scripts", "deadman.py")
PROJ = os.path.expanduser("~/.claude/projects/*/")  # replays run only where these sessions exist
REPLAYS = ["8a409000-351e-47f3-a8d8-9088ca50290a", "c9bcf780-ae4e-47c8-b9fb-2a5c8186423e",
           "0433f2fc"]
ENV = {k: v for k, v in os.environ.items() if not k.startswith("MIN_TOKENS_")}
ENV["MIN_TOKENS_NO_NOTIFY"] = "1"
os.environ.update(MIN_TOKENS_NO_NOTIFY="1")
for k in [k for k in os.environ if k.startswith("MIN_TOKENS_") and k != "MIN_TOKENS_NO_NOTIFY"]:
    del os.environ[k]
spec = importlib.util.spec_from_file_location("guard", GUARD)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
fails = []
CONTRACT = "TASK: find x\nDONE WHEN: found\nRETURN: one line\nBUDGET: %d tool calls"


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  <- %s" % (detail,)))
    if not cond:
        fails.append(name)


def fresh():
    """New guard root and a fake main transcript; returns the base hook input."""
    g.ROOT = tempfile.mkdtemp(prefix="tg-")
    tp = os.path.join(g.ROOT, "proj", "S1.jsonl")
    os.makedirs(tp[:-6] + "/subagents")
    open(tp, "w").close()
    return {"session_id": "S1", "prompt_id": "P1", "transcript_path": tp}


def prompt(base, text, pid="P1"):
    return g.prompt_mode(dict(base, prompt=text, prompt_id=pid), "S1", pid)


def spawn(base, brief, tuid="t1", pid="P1", **kw):
    ti = dict(subagent_type=kw.pop("st", "general-purpose"), description=kw.pop("desc", "d"), prompt=brief, **kw)
    return g.gate(dict(base, tool_name="Agent", tool_use_id=tuid, tool_input=ti, prompt_id=pid), "S1", pid)


def dec(o):
    return (o or {}).get("hookSpecificOutput", {}).get("permissionDecision")


def link(base, aid, tuid, model="sonnet", atype="general-purpose"):
    g.save(base["transcript_path"][:-6] + "/subagents/agent-%s.meta.json" % aid,
           {"agentType": atype, "toolUseId": tuid, "model": model})


def call(base, aid, tool="Read", ti=None, pid="P1"):
    return g.inagent(dict(base, agent_id=aid, agent_type="general-purpose", tool_name=tool,
                          tool_input=ti or {}, prompt_id=pid), "S1", pid)


def asst(model, ctx, out=500, mid=None, tool=True):
    content = [{"type": "tool_use", "id": "x", "name": "Read", "input": {}}] if tool else [{"type": "text", "text": "ok"}]
    return {"type": "assistant", "message": {"id": mid or "m%f" % time.time(), "model": model, "content": content,
            "usage": {"input_tokens": 0, "cache_read_input_tokens": ctx, "cache_creation_input_tokens": 0,
                      "output_tokens": out}}}


def append(path, recs):
    with open(path, "a") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")


# ---------------- spawn gate ----------------
b = fresh()
prompt(b, "please research the market")
check("01 fast path: an ordinary main-thread call returns nothing",
      subprocess.run([sys.executable, GUARD, "pre"], input=json.dumps(dict(b, tool_name="Bash")),
                                         capture_output=True, text=True, env=ENV).stdout == "")
r = spawn(b, "Research everything about X, be thorough.")
check("02 brief without the contract is refused", dec(r) == "deny")
check("03 refusal names what's missing and gives the template",
      "TASK" in r["hookSpecificOutput"]["permissionDecisionReason"] and "BUDGET: N tool calls" in r["hookSpecificOutput"]["permissionDecisionReason"])
spawn(b, "again, vague")
r = spawn(b, "third vague try")
check("04 third refusal in one prompt goes through with defaults (never deadlocks)", dec(r) == "allow")
check("05 ... and leaves a health event", "contract" in open(os.path.join(g.ROOT, "health.jsonl")).read())

b = fresh(); prompt(b, "x")
r = spawn(b, CONTRACT % 5)
u = r["hookSpecificOutput"]["updatedInput"]
check("06 unnamed general-purpose gets sonnet at medium", u.get("model") == "sonnet" and u.get("effort") == "medium", u)
check("07 spawn shows the user a spend line", "reserved" in r.get("systemMessage", ""), r.get("systemMessage"))
r = spawn(b, CONTRACT % 5, tuid="t2", model="opus", effort="high")
check("08 opus is forced to low effort", r["hookSpecificOutput"]["updatedInput"].get("effort") == "low")
r = spawn(b, CONTRACT % 5, tuid="t3", model="haiku", effort="high")
check("09 haiku loses its effort setting", "effort" not in r["hookSpecificOutput"]["updatedInput"])
b = fresh(); prompt(b, "x")
r = spawn(b, CONTRACT % 5, st="min-tokens:researcher", model="opus", effort="max")
u = r["hookSpecificOutput"]["updatedInput"]
check("10 typed agent: model and effort dropped so its definition applies", "model" not in u and "effort" not in u, u)
r = spawn(b, CONTRACT % 99, tuid="t9", st="min-tokens:scout")
check("11 BUDGET above the tier max is clamped", json.load(open(os.path.join(g.ROOT, "S1", "r-t9.json")))["budget"] == 15)
r = spawn(b, CONTRACT % 5, tuid="tf", st="fork")
check("12 fork refused when the user didn't ask for one", dec(r) == "deny")
b = fresh(); prompt(b, "fork this into a side agent please")
check("13 fork allowed when the user's message asks for it", dec(spawn(b, CONTRACT % 5, st="fork")) == "allow")

b = fresh(); prompt(b, "x")
spawn(b, CONTRACT % 25, tuid="a")
r = spawn(b, CONTRACT % 25, tuid="b")
check("14 a spawn that would pass the $3 ceiling is refused", dec(r) == "deny" and "ceiling" in r["hookSpecificOutput"]["permissionDecisionReason"])
cmd = prompt(b, "/min-tokens budget 10", pid="P2")
check("15 /min-tokens budget is answered locally (blocked, zero tokens)", cmd and cmd.get("decision") == "block")
prompt(b, "go on", pid="P3")
spawn(b, CONTRACT % 25, tuid="c", pid="P3")
check("16 ... and the next message gets the raised ceiling", dec(spawn(b, CONTRACT % 25, tuid="d", pid="P3")) == "allow")
prompt(b, "next", pid="P4")
spawn(b, CONTRACT % 25, tuid="e", pid="P4")
check("17 ... which resets after that message", dec(spawn(b, CONTRACT % 25, tuid="f", pid="P4")) == "deny")
b = fresh(); prompt(b, "x")
spawn(b, CONTRACT % 20, tuid="r1", st="min-tokens:researcher")
check("18 two typed Sonnet researchers at 20 calls fit under $3",
      dec(spawn(b, CONTRACT % 20, tuid="r2", st="min-tokens:researcher")) == "allow")

b = fresh(); prompt(b, "just answer")
r = g.workflow_gate(dict(b, tool_name="Workflow"), "S1", "P1")
check("19 a workflow launch is held until the user OKs it", dec(r) == "deny")
b = fresh(); prompt(b, "run the ultracode workflow on this")
check("20 ... and passes when the user's message mentions it", g.workflow_gate(dict(b, tool_name="Workflow"), "S1", "P1") is None)

# ---------------- caps inside an agent ----------------
b = fresh(); prompt(b, "x")
spawn(b, CONTRACT % 5, tuid="T1")
link(b, "A1", "T1")
outs = [call(b, "A1") for _ in range(6)]
check("21 calls within budget pass", all(dec(o) != "deny" for o in outs[:5]))
check("22 call past the budget is refused", dec(outs[5]) == "deny" and "Budget spent" in outs[5]["hookSpecificOutput"]["permissionDecisionReason"])
check("23 the agent is warned at 80% of its budget",
      any("Converge" in (o or {}).get("hookSpecificOutput", {}).get("additionalContext", "") for o in outs[:5]))
check("24 a subagent can't start subagents", dec(call(b, "A1", tool="Agent")) == "deny")

b = fresh(); prompt(b, "x")
spawn(b, CONTRACT % 20, tuid="T2"); link(b, "A2", "T2")
append(b["transcript_path"][:-6] + "/subagents/agent-A2.jsonl", [asst("claude-sonnet-5-5", 101000)])
r = call(b, "A2")
check("25 context past the Sonnet cap (100K) is refused", dec(r) == "deny" and "Context cap" in r["hookSpecificOutput"]["permissionDecisionReason"], r)

b = fresh(); prompt(b, "x")
spawn(b, CONTRACT % 20, tuid="T3"); link(b, "A3", "T3")
check("26 raw curl in Bash is refused", dec(call(b, "A3", "Bash", {"command": "curl -sL https://x.com"})) == "deny")
check("27 curl saved to a file is allowed", dec(call(b, "A3", "Bash", {"command": "curl -sL https://x.com -o p.html"})) is None)
check("28 curl piped to head is allowed", dec(call(b, "A3", "Bash", {"command": "curl -s https://x | head -50"})) is None)
r = call(b, "A3", "WebSearch", {"query": "q", "mode": "extended"})
check("29 extended search is switched to standard", r["hookSpecificOutput"]["updatedInput"]["mode"] == "standard")
b = fresh(); prompt(b, "x")
spawn(b, (CONTRACT % 20) + "\nExtended search OK.", tuid="T4"); link(b, "A4", "T4")
check("30 ... unless the brief allows extended", call(b, "A4", "WebSearch", {"query": "q", "mode": "extended"}) is None)

b = fresh(); prompt(b, "x")
spawn(b, CONTRACT % 20, tuid="T5"); link(b, "A5", "T5")
g.save(os.path.join(g.ROOT, "S1", "a-OTHER.json"), {"aid": "OTHER", "pid": "P1", "spend": 3.8, "calls": 1})
r = call(b, "A5")
check("31 once the prompt's agents pass 1.25x the ceiling, running agents must return", dec(r) == "deny", r)
for _ in range(6):
    call(b, "A5")
check("32 an agent that keeps calling after refusals raises a health alarm",
      "refusal-loop" in open(os.path.join(g.ROOT, "health.jsonl")).read())

b = fresh(); prompt(b, "x")
r = g.start(dict(b, agent_id="A6", agent_type="general-purpose"), "S1", "P1")
check("33 every subagent gets the contract injected at start",
      "hard budget" in r["hookSpecificOutput"]["additionalContext"])
link(b, "A7", "T7")
check("34 an agent that skipped the gate gets tier defaults (sonnet: 20 calls)",
      all(dec(call(b, "A7")) != "deny" for _ in range(20)) and dec(call(b, "A7")) == "deny")

# ---------------- watchdog, kill switch, self-test, crash ----------------
b = fresh(); prompt(b, "x")
sub = b["transcript_path"][:-6] + "/subagents/"
g.save(sub + "agent-ZZ.meta.json", {"agentType": "general-purpose", "toolUseId": "tz"})
append(sub + "agent-ZZ.jsonl", [asst("claude-sonnet-5-5", 50000) for _ in range(4)])
w = g.watch(dict(b, hook_event_name="Stop"), "S1", "P1", True)
check("35 watchdog: an agent the guard never saw raises an alarm with its spend",
      w and "ALARM" in w["systemMessage"] and "4 tool calls" in w["systemMessage"], w)
w = g.watch(dict(b), "S1", "P1", True)
check("36 ... once", not w or "ALARM" not in w["systemMessage"], w)
b = fresh(); prompt(b, "x")
spawn(b, CONTRACT % 5, tuid="T8"); link(b, "A8", "T8"); call(b, "A8"); call(b, "A8")
w = g.watch(dict(b), "S1", "P1", True)
check("37 the reply ends with this message's agent spend", w and "1 agent this message, 2 tool calls" in w["systemMessage"], w)
g.health("S1", "degraded", "test degraded event")
w = g.watch(dict(b), "S1", "P1", True)
check("38 health events surface under the next reply", w and "test degraded event" in w["systemMessage"], w)
append(b["transcript_path"], [asst("claude-opus-5-5", 0, out=420000, tool=False)])
w = g.watch(dict(b), "S1", "P1", True)
w2 = g.watch(dict(b), "S1", "P1", True)
check("39 main-thread spend past $10 in one message alerts once",
      (w and "main thread" in w["systemMessage"]) and not (w2 and "main thread" in w2["systemMessage"]), (w, w2))
prompt(b, "/min-tokens guard off", pid="P9")
check("40 guard off: the gate stands aside", subprocess.run(
    [sys.executable, GUARD, "pre"], input=json.dumps(dict(b, tool_name="Agent", tool_input={"prompt": "vague"})),
    capture_output=True, text=True, env=dict(ENV, CLAUDE_CONFIG_DIR=os.path.dirname(g.ROOT) + "/x")).returncode == 0)
w = g.watch(dict(b), "S1", "P1", True)
check("41 ... and every reply says the guard is OFF", w and "OFF" in w["systemMessage"], w)

check("42 self-test passes", g.selftest("S1") == [])
cfg = tempfile.mkdtemp()
p = subprocess.run([sys.executable, GUARD, "pre"], input='{"agent_id": 5, "session_id": "s", "transcript_path": 7}',
                   capture_output=True, text=True, env=dict(ENV, CLAUDE_CONFIG_DIR=cfg))
check("43 a crash exits 0 (the call goes through) and leaves a health event",
      p.returncode == 0 and "crashed" in open(os.path.join(cfg, ".min-tokens-guard", "health.jsonl")).read(), p.stderr[-300:])
cfg = tempfile.mkdtemp()
t0 = time.time()
for i in range(5):
    subprocess.run([sys.executable, GUARD, "pre"], capture_output=True, text=True, env=dict(ENV, CLAUDE_CONFIG_DIR=cfg),
                   input=json.dumps({"session_id": "s", "prompt_id": "p", "agent_id": "a", "tool_name": "Read",
                                     "transcript_path": "/nonexistent/x.jsonl", "tool_input": {}}))
check("44 a subagent call costs under 200ms", (time.time() - t0) / 5 < 0.2, "%.0fms" % ((time.time() - t0) * 200))

# ---------------- dead-man's switch ----------------
cfg = tempfile.mkdtemp()
tp = os.path.join(cfg, "proj", "D1.jsonl")
os.makedirs(tp[:-6] + "/subagents")
append(tp[:-6] + "/subagents/agent-Q.jsonl", [asst("claude-sonnet-5-5", 1000) for _ in range(3)])
run = lambda: subprocess.run([sys.executable, DEADMAN], input=json.dumps({"session_id": "D1", "transcript_path": tp}),
                             capture_output=True, text=True, env=dict(ENV, CLAUDE_CONFIG_DIR=cfg)).stdout
check("45 dead-man: agents ran and the guard left no trace -> alarm", "did not run" in run())
check("46 ... once per session", run() == "")
cfg2 = tempfile.mkdtemp()
os.makedirs(os.path.join(cfg2, ".min-tokens-guard", "D1"))
open(os.path.join(cfg2, ".min-tokens-guard", "D1", "a-Q.json"), "w").write("{}")
check("47 dead-man: silent when the guard saw the agents", subprocess.run(
    [sys.executable, DEADMAN], input=json.dumps({"session_id": "D1", "transcript_path": tp}),
    capture_output=True, text=True, env=dict(ENV, CLAUDE_CONFIG_DIR=cfg2)).stdout == "")


# ---------------- replays on real transcripts ----------------
def replay(sess_dir, budget=25):
    """Feed every subagent of a real session to the guard as a Sonnet agent with this BUDGET.
    Returns [(agent, real calls, real $, calls allowed, $ when stopped)]."""
    rows = []
    for tr in sorted(glob.glob(sess_dir + "/subagents/agent-*.jsonl")):
        b = fresh()
        prompt(b, "replay")
        aid = os.path.basename(tr)[6:-6]
        spawn(b, CONTRACT % budget, tuid="R" + aid)
        link(b, aid, "R" + aid)
        dst = b["transcript_path"][:-6] + "/subagents/agent-%s.jsonl" % aid
        allowed = stopped_at = None
        real_calls = 0
        with open(tr) as src, open(dst, "a") as out:
            for line in src:
                out.write(line)
                out.flush()
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get("type") != "assistant":
                    continue
                for c in (o.get("message") or {}).get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "tool_use":
                        real_calls += 1
                        r = call(b, aid, c.get("name"), c.get("input"))
                        why = (r or {}).get("hookSpecificOutput", {}).get("permissionDecisionReason", "")
                        if stopped_at is None and any(k in why for k in ("Budget spent", "Context cap", "limit is used up")):
                            stopped_at = g.load(os.path.join(g.ROOT, "S1", "a-%s.json" % aid)).get("spend", 0.0)
                            allowed = real_calls - 1
        full = g.scan(tr, {}).get("spend", 0.0)
        rows.append((aid[:8], real_calls, full, allowed if allowed is not None else real_calls,
                     stopped_at if stopped_at is not None else full))
    return rows


for name in REPLAYS:
    hits = glob.glob(PROJ + name + "*")
    d = next((h for h in hits if os.path.isdir(h)), None)
    if not d or not glob.glob(d + "/subagents/agent-*.jsonl"):
        print("SKIP replay %s (transcripts not on this machine)" % name)
        continue
    rows = replay(d)
    real = sum(r[2] for r in rows)
    capped = sum(r[4] for r in rows)
    longest = max(r[3] for r in rows)
    print("     replay %s: %d agents, real $%.2f -> stopped at $%.2f; most calls any agent kept: %d"
          % (name[:8], len(rows), real, capped, longest))
    check("48 replay %s: no agent runs past its 25-call budget" % name[:8], longest <= 25, longest)
    if name.startswith("8a409000"):
        check("49 replay 8a409000: the burnt prompt's agents cost under 40%% of what they did (real $%.2f)" % real,
              capped < 0.4 * real, "%.2f" % capped)
        main_inputs = []
        for line in open(d + ".jsonl"):
            if '"name":"Agent"' in line and '"type":"assistant"' in line:
                o = json.loads(line)
                main_inputs += [c["input"] for c in o["message"]["content"] if c.get("type") == "tool_use" and c["name"] == "Agent"]
        b = fresh(); prompt(b, "replay")
        refused = sum(1 for i, ti in enumerate(main_inputs[:2]) if dec(g.gate(
            dict(b, tool_name="Agent", tool_use_id="m%d" % i, tool_input=ti), "S1", "P1")) == "deny")
        check("50 replay 8a409000: its open-ended briefs are refused at the gate", refused == 2, refused)

print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
