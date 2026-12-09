#!/usr/bin/env python3
"""Did the v7 delegation guard work? Before/after report from transcripts plus the guard's own ledgers.

Usage: python3 scripts/guard-report.py [--split 2026-12-09T19:50] [--days 14]
  --split  when v7 went live (local time). "Before" is the --days window ahead of it; "after" is
           everything since, so read the after numbers with their session count in mind.

Spend is API list prices ($/M; the 1h cache write bills 2x input), the same as the guard uses.
Transcripts give the same metrics for both windows (agent spend, calls, context, model mix);
the ledgers in ~/.claude/.min-tokens-guard/ add what only v7 records (caps hit, refusals,
ceiling overrides, alarms). Outcome quality isn't measurable from logs; the proxy here is
how often a capped agent was followed by another spawn in the same message."""
import argparse, datetime, glob, json, os, re, statistics

PRICE = {"haiku": (1.0, 5.0), "sonnet": (3.0, 15.0), "opus": (5.0, 25.0)}
CFG = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
TOOL_USE = re.compile(rb'"type":\s*"tool_use"')
seen = set()


def tier(m):
    m = (m or "").lower()
    return next((t for t in PRICE if t in m), "opus" if "fable" in m else None)


def read(path):
    """$ spend, API calls, tool calls, max context, model tiers; messages deduped across files."""
    spend, calls, ctx, tiers, last = 0.0, 0, 0, set(), {}
    with open(path, "rb") as f:
        raw = f.read()
    for line in raw.splitlines():
        if b'"usage"' not in line:
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        m = o.get("message") if o.get("type") == "assistant" else None
        u = m.get("usage") if isinstance(m, dict) else None
        t = tier(m.get("model")) if u else None
        if not t:
            continue
        pin, pout = PRICE[t]
        c = (pin * (u.get("input_tokens", 0) + 0.1 * u.get("cache_read_input_tokens", 0)
                    + 2 * u.get("cache_creation_input_tokens", 0)) + pout * u.get("output_tokens", 0)) / 1e6
        last[m.get("id")] = c  # a message repeats per content block; the last copy is final
        tiers.add(t)
        ctx = max(ctx, u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0))
    new = {k: v for k, v in last.items() if k not in seen}
    seen.update(new)
    return sum(new.values()), len(new), len(TOOL_USE.findall(raw)), ctx, tiers


def pct(xs, q):
    if not xs:
        return 0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def window(t0, t1):
    main = 0.0
    agents, sessions = [], {}
    for f in glob.glob(os.path.join(CFG, "projects", "*", "*.jsonl")):
        mt = os.path.getmtime(f)
        subs = [s for s in glob.glob(f[:-6] + "/subagents/agent-*.jsonl") if t0 <= os.path.getmtime(s) < t1]
        if not (t0 <= mt < t1) and not subs:
            continue
        if t0 <= mt < t1:
            main += read(f)[0]
        for s in subs:
            sp, calls, tools, ctx, tiers = read(s)
            agents.append(dict(spend=sp, calls=calls, tools=tools, ctx=ctx, tiers=tiers))
            sessions[f] = sessions.get(f, 0.0) + sp
    return main, agents, sessions


def show(label, main, agents, sessions):
    a = sum(x["spend"] for x in agents)
    tools = [x["tools"] for x in agents]
    print("\n== %s" % label)
    if not agents:
        print("  no subagents ran (main thread $%.2f)" % main)
        return
    print("  spend: main $%.2f, agents $%.2f (%.0f%% of total)" % (main, a, 100 * a / max(main + a, 1e-9)))
    print("  agents: %d in %d sessions; tool calls p50 %d, p90 %d, max %d; over 25 calls: %d (%.0f%%)" % (
        len(agents), len(sessions), pct(tools, .5), pct(tools, .9), max(tools),
        sum(t > 25 for t in tools), 100 * sum(t > 25 for t in tools) / len(agents)))
    print("  agent context: p90 %dK, max %dK; agent $: p50 %.2f, p90 %.2f, max %.2f" % (
        pct([x["ctx"] for x in agents], .9) // 1000, max(x["ctx"] for x in agents) // 1000,
        pct([x["spend"] for x in agents], .5), pct([x["spend"] for x in agents], .9), max(x["spend"] for x in agents)))
    mix = {}
    for x in agents:
        for t in x["tiers"] or {"?"}:
            mix[t] = mix.get(t, 0) + 1
    print("  model mix: " + ", ".join("%s %d" % kv for kv in sorted(mix.items())))
    big = sorted(sessions.values(), reverse=True)
    print("  sessions with agents over $10: %d; worst session's agents $%.2f" % (sum(v > 10 for v in big), big[0]))


def ledgers(t0):
    L, P, H = [], [], []
    root = os.path.join(CFG, ".min-tokens-guard")
    for f in glob.glob(root + "/*/a-*.json"):
        if os.path.getmtime(f) >= t0:
            try:
                L.append(json.load(open(f)))
            except Exception:
                pass
    for f in glob.glob(root + "/*/p-*.json"):
        if os.path.getmtime(f) >= t0:
            try:
                P.append(json.load(open(f)))
            except Exception:
                pass
    try:
        for line in open(os.path.join(root, "health.jsonl")):
            e = json.loads(line)
            if e.get("ts", 0) >= t0:
                H.append(e)
    except OSError:
        pass
    return L, P, H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="2026-12-09T19:50")
    ap.add_argument("--days", type=int, default=14)
    a = ap.parse_args()
    split = datetime.datetime.fromisoformat(a.split).timestamp()
    now = datetime.datetime.now().timestamp()
    after = window(split, now)  # read "after" first: a message counts once, in the later window
    before = window(split - a.days * 86400, split)
    show("before v7 (%d days)" % a.days, *before)
    show("after v7 (%.1f days)" % ((now - split) / 86400), *after)
    L, P, H = ledgers(split)
    if L or P or H:
        print("\n== guard ledger since v7")
        capped = [x for x in L if x.get("calls", 0) > x.get("budget", 1e9) or x.get("refused", 0)]
        print("  agents seen: %d (unreserved, i.e. bypassed the gate: %d); stopped at a cap: %d" % (
            len(L), sum(not x.get("reserved") for x in L), len(capped)))
        print("  messages: %d; with a raised ceiling: %d; briefs refused at the gate: %d" % (
            len(P), sum(float(p.get("ceiling") or 3) != 3 for p in P), sum(p.get("refusals", 0) for p in P)))
        kinds = {}
        for e in H:
            kinds[e.get("kind")] = kinds.get(e.get("kind"), 0) + 1
        print("  health events: " + (", ".join("%s %d" % kv for kv in sorted(kinds.items())) or "none"))
        capped_pids = {x.get("pid") for x in capped}
        respawned = sum(1 for p in P if p.get("reservations") and len(p["reservations"]) > 1 and
                        any(r.get("pid") in capped_pids for r in p["reservations"].values()))
        print("  messages where a capped agent was followed by another spawn (quality proxy): %d" % respawned)


if __name__ == "__main__":
    main()
