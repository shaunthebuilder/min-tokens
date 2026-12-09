#!/usr/bin/env python3
"""min-tokens delegation guard (v7): caps what subagents can spend, by script, not by asking.

Modes (argv[1]):
  pre       PreToolUse, every tool. Main-thread Agent call: spawn gate (tier, brief
            contract, per-prompt reservation). Any call inside a subagent: its budget
            (tool calls, context, the prompt's ceiling) plus tool policy. Everything
            else exits on the fast path.
  start     SubagentStart: inject the subagent contract (its budget and how to stop).
  prompt    UserPromptSubmit: open the per-prompt ledger; /min-tokens budget|guard.
  watch     Stop and PostToolBatch: the watchdog. Compares the subagent transcripts on
            disk with the guard's own ledger (any agent it never saw is an alarm),
            reports guard health, the prompt's agent spend and the main-thread alert.
  selftest  SessionStart (detached): run the gate and the cap on synthetic input in a
            temp dir; alarm if either misbehaves.

Measured 2026-12-09 on Claude Code 2.1.335 (live probe): PreToolUse `updatedInput`
rewrites an Agent call's model and effort; a subagent whose tool is refused wraps up
and returns; SubagentStart `additionalContext` reaches the subagent; hook input carries
`prompt_id` (shared by the main thread and its subagents) and, inside a subagent,
`agent_id`/`agent_type`; `transcript_path` is the MAIN transcript, the subagent's is
<main minus .jsonl>/subagents/agent-<agent_id>.jsonl; a general-purpose agent starts at
~48K tokens before doing anything.

Failure policy: degrade, never deadlock, never fail silently. Counting runs first and
needs nothing but the ledger; the transcript-based checks (context, spend) are wrapped,
so if they break the call cap still holds. Any error lets the call through and writes
a health event that `watch` shows under the reply (severe ones also raise a macOS
notification). A brief refused twice in one prompt goes through on the third try with
tier defaults. Prices are API list prices ($/M); the 1h cache write bills 2x input.
"""
import fcntl, glob, json, os, re, subprocess, sys, tempfile, time

CONFIG_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
ROOT = os.path.join(CONFIG_DIR, ".min-tokens-guard")
CEILING = float(os.environ.get("MIN_TOKENS_CEILING", "3"))        # $ of agent spend per prompt
MAIN_ALERT = float(os.environ.get("MIN_TOKENS_MAIN_ALERT", "10"))  # $ of main-thread spend per prompt
OVERRUN = 1.25  # running agents are told to return once actual spend passes ceiling x this

TIERS = {
    "haiku": dict(max=15, default=10, ctx=60000, effort=None),
    "sonnet": dict(max=25, default=20, ctx=100000, effort="medium"),
    "opus": dict(max=40, default=25, ctx=120000, effort="low"),
}
PRICE = {"haiku": (1.0, 5.0), "sonnet": (3.0, 15.0), "opus": (5.0, 25.0)}
TYPED = {"scout": "haiku", "researcher": "sonnet", "builder": "opus"}
SET_MODEL = {"general-purpose", "claude", "Plan"}           # these inherit the main model if unnamed
NO_CONTRACT = {"web-fetch", "statusline-setup", "claude-code-guide"}
BASE_TYPED, BASE_OTHER = 15000, 50000  # starting context, tokens (other: measured ~48K)
GROWTH, OUT_PER_CALL = 4000, 1200      # assumed tokens added and written per call

REQUIRED = ("TASK", "DONE WHEN", "RETURN", "BUDGET")
LABEL = {k: re.compile(r"^[ \t>*_#-]*" + k.replace(" ", r"[ _-]*") + r"[ \t*_]*:", re.I | re.M)
         for k in REQUIRED}
BUDGET_RE = re.compile(r"^[ \t>*_#-]*BUDGET[ \t*_]*:[^\d\n]{0,40}(\d+)", re.I | re.M)
EXT_OK_RE = re.compile(r"extended(\s+search)?\s+(ok|allowed)", re.I)
FETCH_RE = re.compile(r"\b(curl|wget)\b")
FETCH_SAFE_RE = re.compile(r"\|\s*(head|tail|grep|jq|wc)\b|\s-o\s|--output|>\s*\S")
TOOL_USE_RE = re.compile(rb'"type":\s*"tool_use"')
CMD_RE = re.compile(r"^/min-tokens(?::min-tokens)?\s+(budget|guard)\b\s*(\S*)\s*$", re.I)

TEMPLATE = (
    "TASK: one question or one change, in one sentence\n"
    "KNOWN: facts you already have (the agent won't re-check them)\n"
    "SCOPE: sources or files in; what's out, including sibling agents' topics\n"
    "DONE WHEN: the stop rule\n"
    "RETURN: format, at most N words; long notes to a file, return its path\n"
    "BUDGET: N tool calls (at most Haiku 15, Sonnet 25, Opus 40)")
CONTRACT = (
    "[min-tokens] You are a subagent with a hard budget: {budget} tool calls and about {ctx}K tokens "
    "of context. A hook refuses tools past either; you'll get a warning near the end. Stay inside "
    "the brief's SCOPE and treat KNOWN as settled. Stop the moment DONE WHEN is met. For the web, "
    "use WebSearch in standard mode, then WebFetch with a specific question; never fetch raw pages. "
    "Don't start subagents. Put long notes in a file and return only what RETURN asks, with a source "
    "for each claim. If the budget runs out first, return what you have and name the gap in one line.")


# ---------- storage ----------
def safe(s):
    return re.sub(r"[^\w.-]", "_", str(s or "none"))[:80]


def sdir(sid):
    p = os.path.join(ROOT, safe(sid))
    os.makedirs(p, exist_ok=True)
    return p


def load(path):
    try:
        with open(path) as f:
            v = json.load(f)
            return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def save(path, obj):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


class Locked:
    """flock on a side file: parallel tool calls in one agent, parallel Agent calls."""
    def __init__(self, path):
        self.path = path + ".lock"

    def __enter__(self):
        self.f = open(self.path, "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


# ---------- alarms ----------
def notify(msg, kind="alarm"):
    """macOS notification, at most one per kind per 10 minutes. Never raises."""
    if os.environ.get("MIN_TOKENS_NO_NOTIFY"):
        return
    try:
        p = os.path.join(ROOT, "notified.json")
        seen = load(p)
        if time.time() - seen.get(kind, 0) < 600:
            return
        seen[kind] = time.time()
        save(p, seen)
        text = msg.replace("\\", "").replace('"', "'").replace("\n", " ")[:220]
        subprocess.Popen(["osascript", "-e", 'display notification "%s" with title "min-tokens guard"' % text],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass


def health(sid, kind, msg, severe=False):
    """Append a health event; `watch` shows it under the next reply. Never raises."""
    try:
        os.makedirs(ROOT, exist_ok=True)
        with open(os.path.join(ROOT, "health.jsonl"), "a") as f:
            f.write(json.dumps({"ts": time.time(), "sid": sid, "kind": kind, "msg": msg}) + "\n")
    except Exception:
        pass
    if severe:
        notify(msg, kind)


# ---------- money and context ----------
def tier_of(model):
    m = (model or "").lower()
    for t in ("haiku", "sonnet", "opus"):
        if t in m:
            return t
    return "opus" if "fable" in m else None


def cost(u, model):
    t = tier_of(model)
    if not t:
        return 0.0  # <synthetic> usage-limit replies and the like
    pin, pout = PRICE[t]
    return (pin * (u.get("input_tokens", 0) + 0.1 * u.get("cache_read_input_tokens", 0)
                   + 2 * u.get("cache_creation_input_tokens", 0)) + pout * u.get("output_tokens", 0)) / 1e6


def scan(path, st):
    """Incremental: fold usage since st['off'] into st['spend'] and st['ctx']. Mutates st.
    A message's usage repeats on consecutive lines (one per content block); the last copy wins."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return st
    off = st.get("off", 0)
    if size < off:
        off, st["spend"], st["mid"] = 0, 0.0, None
    if size == off:
        return st
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read()
    end = data.rfind(b"\n") + 1
    for line in data[:end].splitlines():
        if b'"usage"' not in line:
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        m = o.get("message") if o.get("type") == "assistant" else None
        u = m.get("usage") if isinstance(m, dict) else None
        if not u:
            continue
        c = cost(u, m.get("model"))
        if m.get("id") and m.get("id") == st.get("mid"):
            st["spend"] = st.get("spend", 0.0) + c - st.get("last", 0.0)
        else:
            st["spend"] = st.get("spend", 0.0) + c
        st["mid"], st["last"] = m.get("id"), c
        n = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
        if n:
            st["ctx"] = n
    st["off"] = off + end
    return st


def estimate(tier, budget, typed):
    """Expected $ for an agent: cold start plus budget x per-call cost at its average context."""
    pin, pout = PRICE[tier]
    base = BASE_TYPED if typed else BASE_OTHER
    top = min(TIERS[tier]["ctx"], base + budget * GROWTH)
    per_call = (pin * (0.1 * (base + top) / 2 + 2 * GROWTH) + pout * OUT_PER_CALL) / 1e6
    return round(pin * 2 * base / 1e6 + budget * per_call, 2)


# ---------- per-prompt state ----------
def prompt_path(sd, pid):
    return os.path.join(sd, "p-%s.json" % safe(pid))


def prompt_state(sd, pid):
    P = load(prompt_path(sd, pid))
    if not P:  # prompt hook missed (or fired without prompt_id): fall back to the latest one
        latest = load(os.path.join(sd, "session.json")).get("latest_pid")
        if latest and latest != pid:
            P = dict(load(prompt_path(sd, latest)))
            P["reservations"], P["refusals"] = {}, 0
    P.setdefault("ceiling", CEILING)
    P.setdefault("reservations", {})
    P.setdefault("refusals", 0)
    P.setdefault("text", "")
    return P


def ledgers(sd, pid=None):
    out = []
    for p in glob.glob(os.path.join(sd, "a-*.json")):
        L = load(p)
        if L and (pid is None or L.get("pid") == pid):
            out.append(L)
    return out


def agent_spend(sd, pid):
    return sum(L.get("spend", 0.0) for L in ledgers(sd, pid))


# ---------- hook outputs ----------
def pre(decision=None, reason=None, updated=None, ctx=None, msg=None):
    h = {"hookEventName": "PreToolUse"}
    if decision:
        h["permissionDecision"] = decision
    if reason:
        h["permissionDecisionReason"] = reason
    if updated is not None:
        h["updatedInput"] = updated
    if ctx:
        h["additionalContext"] = ctx
    o = {"hookSpecificOutput": h}
    if msg:
        o["systemMessage"] = msg
    return o


def deny(reason, msg=None):
    return pre("deny", "[min-tokens] " + reason, msg=msg)


# ---------- spawn gate (main thread) ----------
def gate(d, sid, pid):
    sd = sdir(sid)
    inp = dict(d.get("tool_input") or {})
    st = inp.get("subagent_type") or "general-purpose"
    with Locked(prompt_path(sd, pid)):
        P = prompt_state(sd, pid)
        if st == "fork" and "fork" not in P["text"].lower():
            return deny("Fork refused: a fork runs on your model at your effort and inherits your whole "
                        "context. Start a fresh agent with a brief instead. If the user asked for a fork, "
                        "they can allow it by mentioning it in their message.")
        name = st.split(":")[-1].lower()
        typed = name in TYPED and (":" not in st or st.split(":")[0].lower() == "min-tokens")
        notes = []
        if typed:
            tier = TYPED[name]
            for k in ("model", "effort"):  # the agent's own definition sets both
                if inp.pop(k, None) is not None:
                    notes.append("dropped %s (the agent type sets it)" % k)
        else:
            m = inp.get("model")
            tier = tier_of(m)
            if tier is None and (m == "inherit" or (not m and st in SET_MODEL)):
                tier, inp["model"] = "sonnet", "sonnet"
                notes.append("model set to sonnet (unnamed agents inherit your model)")
            want = TIERS.get(tier or "sonnet")["effort"]
            if tier and want is None and "effort" in inp:
                inp.pop("effort")
                notes.append("effort dropped for haiku")
            elif tier and want and inp.get("effort") != want:
                inp["effort"] = want
                notes.append("effort set to %s" % want)
        tier = tier or "sonnet"
        brief = inp.get("prompt") or ""
        missing = [k for k in REQUIRED if not LABEL[k].search(brief)]
        if missing and name not in NO_CONTRACT:
            if P["refusals"] < 2:
                P["refusals"] += 1
                save(prompt_path(sd, pid), P)
                return deny("Spawn refused: the brief is missing %s. Rewrite it with these lines, sized as "
                            "tightly as the task allows:\n%s\nPrefer min-tokens:scout (Haiku), "
                            "min-tokens:researcher (Sonnet) or min-tokens:builder (Opus, low effort): they "
                            "start much lighter than general-purpose." % (", ".join(missing), TEMPLATE))
            health(sid, "contract", "A brief without %s went through after two refusals; tier "
                   "defaults and caps still apply." % ", ".join(missing))
        bm = BUDGET_RE.search(brief)
        T = TIERS[tier]
        budget = max(1, min(int(bm.group(1)), T["max"])) if bm else T["default"]
        if bm and int(bm.group(1)) > T["max"]:
            notes.append("BUDGET clamped to %d" % T["max"])
        est = estimate(tier, budget, typed)
        spent = {L.get("tuid"): L.get("spend", 0.0) for L in ledgers(sd, pid)}
        committed = sum(max(r.get("est", 0), spent.get(k, 0)) for k, r in P["reservations"].items())
        ceiling = float(P.get("ceiling") or CEILING)
        if committed + est > ceiling + 1e-9:
            return deny("Spawn refused: this agent would take about $%.2f, and $%.2f of this prompt's $%.2f "
                        "agent ceiling is already committed. Cut its BUDGET, merge it with another agent, use "
                        "a cheaper tier, or do it yourself. If the work truly needs more, tell the user in one "
                        "line what and why: they can raise the ceiling for their next message with "
                        "/min-tokens budget <dollars>." % (est, committed, ceiling),
                        msg="min-tokens: refused an agent (~$%.2f) that would pass this prompt's $%.2f ceiling."
                        % (est, ceiling))
        tuid = d.get("tool_use_id") or "t%d" % int(time.time() * 1000)
        r = dict(pid=pid, tier=tier, budget=budget, est=est, typed=typed, ext_ok=bool(EXT_OK_RE.search(brief)),
                 desc=(inp.get("description") or "")[:60], ts=time.time())
        P["reservations"][tuid] = r
        save(prompt_path(sd, pid), P)
        save(os.path.join(sd, "r-%s.json" % safe(tuid)), r)
    n = len(P["reservations"])
    label = "%s%s" % (tier.capitalize(), (", " + T["effort"]) if T["effort"] else "")
    line = ("min-tokens: agent %d \"%s\" on %s, %d calls, ~$%.2f reserved; $%.2f of $%.2f committed this prompt."
            % (n, r["desc"], label, budget, est, committed + est, ceiling))
    ctx = "[min-tokens] Spawn allowed: %d tool calls, ~$%.2f reserved, $%.2f of $%.2f committed.%s" % (
        budget, est, committed + est, ceiling, (" Adjusted: " + "; ".join(notes) + ".") if notes else "")
    return pre("allow", updated=inp, ctx=ctx, msg=line)


def workflow_gate(d, sid, pid):
    """Ultracode runs multi-agent workflows. The user asked to approve each one. The tool name
    is unverified (min: matched on 'workflow' in the name; confirm against a live ultracode run)."""
    P = prompt_state(sdir(sid), pid)
    if re.search(r"workflow|ultracode", P["text"], re.I):
        return None
    return deny("Starting a multi-agent workflow needs the user's OK under min-tokens. Ask in one line: what "
                "it will run and roughly how many agents. A message from them that mentions the workflow "
                "lets it through.", msg="min-tokens: held a workflow launch until you OK it.")


# ---------- caps inside a subagent ----------
def subagent_paths(d, aid):
    tp = d.get("transcript_path") or ""
    base = tp[:-6] if tp.endswith(".jsonl") else None
    if not base:
        return None, None
    return (os.path.join(base, "subagents", "agent-%s.jsonl" % aid),
            os.path.join(base, "subagents", "agent-%s.meta.json" % aid))


def new_ledger(d, sid, pid, aid, sd, quiet=False):
    _, meta_p = subagent_paths(d, aid)
    meta = load(meta_p) if meta_p else {}
    tuid = meta.get("toolUseId")
    R = load(os.path.join(sd, "r-%s.json" % safe(tuid))) if tuid else {}
    atype = d.get("agent_type") or meta.get("agentType") or ""
    name = atype.split(":")[-1].lower()
    tier = R.get("tier") or TYPED.get(name) or tier_of(meta.get("model")) or "sonnet"
    budget = R.get("budget") or TIERS[tier]["default"]
    if not R and not quiet:
        health(sid, "unreserved", "An agent (%s) started without passing the spawn gate; it gets the %s "
               "defaults (%d calls)." % (atype or "unknown type", tier, budget))
    return dict(aid=aid, tuid=tuid, pid=R.get("pid") or pid, tier=tier, budget=budget,
                ext_ok=R.get("ext_ok", False), type=atype, calls=0, refused=0, warned=False,
                reserved=bool(R), first=time.time())


def inagent(d, sid, pid):
    aid = d["agent_id"]
    sd = sdir(sid)
    lp = os.path.join(sd, "a-%s.json" % safe(aid))
    tool = d.get("tool_name") or ""
    ti = d.get("tool_input") or {}
    with Locked(lp):
        L = load(lp) or new_ledger(d, sid, pid, aid, sd)
        L["calls"] += 1  # first, and needs nothing but the ledger: the cap holds if all else fails
        try:
            tr, _ = subagent_paths(d, aid)
            if tr:
                scan(tr, L)
        except Exception as e:
            health(sid, "degraded", "Context/spend check failed (%s); the call cap still holds." % type(e).__name__)
        T = TIERS.get(L["tier"], TIERS["sonnet"])
        P = load(prompt_path(sd, L["pid"]))
        ceiling = float(P.get("ceiling") or CEILING)
        others = sum(x.get("spend", 0.0) for x in ledgers(sd, L["pid"]) if x.get("aid") != aid)
        res, capped = None, False
        if tool in ("Agent", "Task"):
            res = deny("Subagents can't start subagents under min-tokens. Do it yourself within your "
                       "budget, or return and say what else is needed.")
        elif L["calls"] > L["budget"]:
            capped = True
            res = deny("Budget spent (%d tool calls). No more tools: write your RETURN now from what you "
                       "have, and name any gap in one line." % L["budget"])
        elif L.get("ctx", 0) >= T["ctx"]:
            capped = True
            res = deny("Context cap reached (~%dK of %dK). No more tools: write your RETURN now from what "
                       "you have, and name any gap in one line." % (L["ctx"] // 1000, T["ctx"] // 1000))
        elif others + L.get("spend", 0.0) >= OVERRUN * ceiling:
            capped = True
            res = deny("This prompt's agent spending limit is used up. No more tools: write your RETURN now "
                       "from what you have.")
        elif tool == "Bash" and FETCH_RE.search(ti.get("command") or "") and not FETCH_SAFE_RE.search(ti.get("command") or ""):
            res = deny("Raw page fetches flood your context. Use WebFetch with a specific question, or save "
                       "to a file (-o) and grep it.")
        elif tool == "WebSearch" and ti.get("mode") == "extended" and not L["ext_ok"]:
            res = pre("allow", updated=dict(ti, mode="standard"),
                      ctx="[min-tokens] Search switched to standard mode: the brief didn't allow extended.")
        if capped:
            L["refused"] += 1
            if L["refused"] == 6:
                health(sid, "refusal-loop", "An agent (%s) keeps calling tools after its budget ran out (6 "
                       "refusals). If it doesn't return soon, stop it." % (L["type"] or "?"), severe=True)
        if res is None and not L["warned"] and L["calls"] >= max(2, int(0.8 * L["budget"])):
            L["warned"] = True
            res = pre(ctx="[min-tokens] %d of your %d tool calls are left. Converge: finish the most important "
                      "part and prepare your RETURN." % (max(0, L["budget"] - L["calls"]), L["budget"]))
        save(lp, L)
    try:
        open(os.path.join(sd, "heartbeat"), "w").close()
    except Exception:
        pass
    return res


def start(d, sid, pid):
    aid = d.get("agent_id") or ""
    sd = sdir(sid)
    lp = os.path.join(sd, "a-%s.json" % safe(aid))
    with Locked(lp):
        L = load(lp) or new_ledger(d, sid, pid, aid, sd, quiet=True)
        if L.get("reserved") and not os.path.exists(lp):
            save(lp, L)  # the guard has seen it; an unreserved one is recorded at its first tool call
    T = TIERS.get(L["tier"], TIERS["sonnet"])
    return {"hookSpecificOutput": {"hookEventName": "SubagentStart",
                                   "additionalContext": CONTRACT.format(budget=L["budget"], ctx=T["ctx"] // 1000)}}


# ---------- prompt ----------
def prompt_mode(d, sid, pid):
    sd = sdir(sid)
    sp = os.path.join(sd, "session.json")
    text = (d.get("prompt") or "").strip()
    with Locked(sp):
        S = load(sp)
        S.setdefault("start", time.time())
        m = CMD_RE.match(text)
        if m:
            cmd, arg = m.group(1).lower(), m.group(2).lower()
            if cmd == "budget":
                try:
                    v = float(arg.lstrip("$"))
                    assert 0 < v <= 1000
                except Exception:
                    return {"decision": "block", "reason": "Usage: /min-tokens budget <dollars>, e.g. /min-tokens budget 8"}
                S["pending_ceiling"] = v
                save(sp, S)
                return {"decision": "block", "reason": "Agent ceiling for your next message: $%.2f (default $%.2f). "
                        "It resets after that message." % (v, CEILING)}
            if arg == "off":
                S["off"] = True
                save(sp, S)
                return {"decision": "block", "reason": "Guard OFF for this session: agents are uncapped. A warning "
                        "shows under every reply until /min-tokens guard on."}
            if arg == "on":
                S["off"] = False
                save(sp, S)
                return {"decision": "block", "reason": "Guard on."}
            L = ledgers(sd)
            return {"decision": "block", "reason": "Guard %s. Ceiling $%.2f per message. This session: %d agents, "
                    "%d tool calls, $%.2f." % ("OFF" if S.get("off") else "on", CEILING, len(L),
                                               sum(x.get("calls", 0) for x in L), sum(x.get("spend", 0) for x in L))}
        main = S.get("main") or {}
        try:
            tp = d.get("transcript_path")
            if tp:
                scan(tp, main)
        except Exception:
            pass
        S["main"] = main
        key = pid or "latest"
        P = dict(text=text[:4000], ceiling=S.pop("pending_ceiling", None) or CEILING, reservations={},
                 refusals=0, ts=time.time(), main_base=main.get("spend", 0.0))
        save(prompt_path(sd, key), P)
        S["latest_pid"] = key
        save(sp, S)
    return None


# ---------- watchdog ----------
def watch(d, sid, pid, stop):
    if d.get("agent_id"):
        return None
    sd = sdir(sid)
    sp = os.path.join(sd, "session.json")
    msgs = []
    with Locked(sp):
        S = load(sp)
        S.setdefault("start", time.time())
        if not stop and time.time() - S.get("last_watch", 0) < 60:
            return None
        S["last_watch"] = time.time()
        if S.get("off"):
            if stop:
                msgs.append("min-tokens guard is OFF for this session: agents are uncapped. /min-tokens guard on restores it.")
        else:
            tp = d.get("transcript_path") or ""
            alerted = S.setdefault("alerted", [])
            for meta_p in glob.glob(tp[:-6] + "/subagents/agent-*.meta.json") if tp.endswith(".jsonl") else []:
                aid = os.path.basename(meta_p)[6:-10]
                tr = meta_p[:-10] + ".jsonl"
                if aid in alerted or os.path.exists(os.path.join(sd, "a-%s.json" % safe(aid))):
                    continue
                try:
                    if os.path.getmtime(tr) < S["start"] - 5:
                        continue
                    with open(tr, "rb") as f:
                        n = len(TOOL_USE_RE.findall(f.read()))
                except OSError:
                    continue
                if n >= 3:
                    alerted.append(aid)
                    spend = scan(tr, {}).get("spend", 0.0)
                    m = ("min-tokens ALARM: an agent (%s) ran %d tool calls, ~$%.2f, without the guard's caps. "
                         "Caps did not apply to it; stop it if it's still running." % (
                             load(meta_p).get("agentType", "?"), n, spend))
                    msgs.append(m)
                    notify(m, "unguarded")
        # health events for this session since last report
        hp = os.path.join(ROOT, "health.jsonl")
        try:
            size = os.path.getsize(hp)
            off = S["health_off"] if "health_off" in S else max(0, size - 20000)  # first look: recent tail
            if off > size:
                off = 0
            with open(hp, "rb") as f:
                f.seek(off)
                chunk = f.read()
            S["health_off"] = off + chunk.rfind(b"\n") + 1
            for line in chunk.splitlines():
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if e.get("sid") in (sid, "*") and e.get("ts", 0) >= S["start"] - 60:
                    msgs.append("min-tokens guard: " + e.get("msg", ""))
        except OSError:
            pass
        P = load(prompt_path(sd, pid)) or load(prompt_path(sd, S.get("latest_pid", "")))
        try:
            main = S.get("main") or {}
            if d.get("transcript_path"):
                scan(d["transcript_path"], main)
            S["main"] = main
            mspend = main.get("spend", 0.0) - P.get("main_base", main.get("spend", 0.0))
            if P and mspend >= MAIN_ALERT and not P.get("main_alerted"):
                P["main_alerted"] = True
                save(prompt_path(sd, pid or S.get("latest_pid", "")), P)
                m = ("min-tokens: this message has used ~$%.2f on the main thread (alert at $%.0f). Nothing was "
                     "stopped; check it's still worth it." % (mspend, MAIN_ALERT))
                msgs.append(m)
                notify(m, "main")
        except Exception:
            pass
        if stop and not S.get("off"):
            L = ledgers(sd, pid or S.get("latest_pid"))
            if L:
                msgs.append("min-tokens: %d agent%s this message, %d tool calls, ~$%.2f of the $%.2f ceiling." % (
                    len(L), "" if len(L) == 1 else "s", sum(x.get("calls", 0) for x in L),
                    sum(x.get("spend", 0.0) for x in L), float(P.get("ceiling") or CEILING)))
        save(sp, S)
    return {"systemMessage": "\n".join(msgs)} if msgs else None


# ---------- self-test ----------
def selftest(sid):
    global ROOT
    real, ROOT = ROOT, tempfile.mkdtemp(prefix="mt-guard-")
    os.environ["MIN_TOKENS_NO_NOTIFY"] = "1"
    fails = []
    t0 = time.time()
    try:
        base = {"session_id": "selftest", "prompt_id": "p1", "transcript_path": os.path.join(ROOT, "main.jsonl")}
        prompt_mode(dict(base, prompt="research x"), "selftest", "p1")
        r = gate(dict(base, tool_name="Agent", tool_use_id="t1",
                      tool_input={"subagent_type": "general-purpose", "prompt": "look into everything"}), "selftest", "p1")
        if r["hookSpecificOutput"].get("permissionDecision") != "deny":
            fails.append("gate let a brief without a contract through")
        r = gate(dict(base, tool_name="Agent", tool_use_id="t2", tool_input={
            "subagent_type": "general-purpose", "description": "x",
            "prompt": "TASK: a\nDONE WHEN: b\nRETURN: c\nBUDGET: 3 tool calls"}), "selftest", "p1")
        h = r["hookSpecificOutput"]
        if h.get("permissionDecision") != "allow" or h.get("updatedInput", {}).get("model") != "sonnet":
            fails.append("gate did not allow a valid brief on sonnet")
        os.makedirs(os.path.join(ROOT, "main", "subagents"))
        save(os.path.join(ROOT, "main", "subagents", "agent-aSelf.meta.json"),
             {"agentType": "general-purpose", "toolUseId": "t2", "model": "sonnet"})
        sub = dict(base, agent_id="aSelf", agent_type="general-purpose", tool_name="Read", tool_input={})
        outs = [inagent(sub, "selftest", "p1") for _ in range(4)]
        if not outs[3] or outs[3]["hookSpecificOutput"].get("permissionDecision") != "deny":
            fails.append("the call cap did not refuse call 4 of a 3-call budget")
    except Exception as e:
        fails.append("crashed: %s: %s" % (type(e).__name__, e))
    finally:
        os.environ.pop("MIN_TOKENS_NO_NOTIFY", None)
        ROOT = real
    if time.time() - t0 > 2:
        fails.append("too slow (%.1fs)" % (time.time() - t0))
    if fails:
        health(sid, "selftest", "Self-test FAILED, so agent caps may not hold this session: " + "; ".join(fails),
               severe=True)
    return fails


def main(mode):
    if os.environ.get("MIN_TOKENS_CHILD"):
        return None
    d = json.loads(sys.stdin.read().lstrip("﻿") or "{}")
    sid = d.get("session_id") or "nosession"
    pid = d.get("prompt_id") or ""
    if mode == "selftest":
        selftest(sid)
        return None
    if mode == "pre":
        tool = d.get("tool_name") or ""
        if not d.get("agent_id") and tool not in ("Agent", "Task") and "workflow" not in tool.lower():
            return None  # fast path: an ordinary main-thread call
    if mode == "prompt":
        return prompt_mode(d, sid, pid)
    if mode == "watch":
        return watch(d, sid, pid, "--stop" in sys.argv)
    if load(os.path.join(sdir(sid), "session.json")).get("off"):
        return None
    if mode == "start":
        return start(d, sid, pid)
    if d.get("agent_id"):
        return inagent(d, sid, pid)
    if d.get("tool_name") in ("Agent", "Task"):
        return gate(d, sid, pid)
    return workflow_gate(d, sid, pid)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "pre"
    try:
        out = main(mode)
        if out:
            sys.stdout.write(json.dumps(out))
    except Exception as e:  # never break a session; always leave a trace
        health("*", "error", "The guard crashed in %s mode (%s: %s); that call went through uncapped."
               % (mode, type(e).__name__, str(e)[:120]), severe=mode in ("pre", "start"))
