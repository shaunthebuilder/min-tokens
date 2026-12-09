#!/usr/bin/env python3
"""min-tokens dead-man's switch: a user-level Stop hook that lives OUTSIDE the plugin.

Installed to ~/.claude/hooks/min-tokens-deadman.py and registered in ~/.claude/settings.json,
so it still runs when the plugin is disabled, uninstalled or broken by an update. If agents
ran in this session (3+ tool calls each, in the last 30 minutes) and the guard left no ledger
for any of them, the guard did not run: say so under the reply and raise a notification.
Partial misses are the plugin watchdog's job. Once per session. Never raises."""
import glob, json, os, subprocess, sys, time, re

TOOL_USE = re.compile(rb'"type":\s*"tool_use"')


def main():
    d = json.loads(sys.stdin.read().lstrip("﻿") or "{}")
    tp, sid = d.get("transcript_path") or "", d.get("session_id") or ""
    if d.get("agent_id") or not tp.endswith(".jsonl") or not sid:
        return
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    gd = os.path.join(cfg, ".min-tokens-guard", re.sub(r"[^\w.-]", "_", sid)[:80])
    mark = os.path.join(cfg, ".min-tokens-guard", "deadman-" + re.sub(r"[^\w.-]", "_", sid)[:80])
    if os.path.exists(mark) or glob.glob(os.path.join(gd, "a-*.json")):
        return
    try:
        if json.load(open(os.path.join(gd, "session.json"))).get("off"):
            return  # the user switched the guard off; the plugin says so under every reply
    except Exception:
        pass
    now, ran = time.time(), 0
    for tr in glob.glob(tp[:-6] + "/subagents/agent-*.jsonl"):
        try:
            if now - os.path.getmtime(tr) < 1800 and len(TOOL_USE.findall(open(tr, "rb").read())) >= 3:
                ran += 1
        except OSError:
            pass
    if not ran:
        return
    msg = ("min-tokens ALARM: the delegation guard did not run. %d agent(s) ran uncapped in this session. "
           "Check that the min-tokens plugin is enabled and up to date (claude plugin list)." % ran)
    os.makedirs(os.path.dirname(mark), exist_ok=True)
    open(mark, "w").close()
    if not os.environ.get("MIN_TOKENS_NO_NOTIFY"):
        subprocess.Popen(["osascript", "-e", 'display notification "%s" with title "min-tokens"' % msg.replace('"', "'")],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    sys.stdout.write(json.dumps({"systemMessage": msg}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
