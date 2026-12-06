#!/usr/bin/env python3
"""Tests for hooks/recover.py v6.1: the verbatim thread dump (no model call).

The v6 tests for the `claude -p` recovery are archived with it at
.claude/notes/recover-v6.py's era; this file covers the deterministic path.
"""
import json, os, subprocess, sys, tempfile, time, glob

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "recover.py")
STATE = "# STATE: test\n<!-- state v6 -->\n## Now\nx\n## Unverified\n- something\n## Map\n- y\n"
ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1; print(f"  PASS {name}")
    else:
        fail += 1; print(f"  FAIL {name}  <- {extra}")


def lines_for(tag, n, save_at=None, start=0):
    out = []
    for i in range(start, start + n):
        out.append({"type": "user", "message": {"content": f"{tag} prompt blk{i} with some words"}})
        out.append({"type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": "SECRET-THINKING " * 20},
            {"type": "text", "text": f"{tag} reply blk{i} " * 30},
            {"type": "tool_use", "name": "Read", "input": {"file_path": "/x/a.py"}}]}})
        out.append({"type": "user", "message": {"content": [{"type": "tool_result", "content": "BLOAT " * 300}]}})
        if save_at is not None and i == save_at:
            out.append({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": "/p/.claude/state.md"}}]}})
    out.append({"type": "user", "isCompactSummary": True, "message": {"content": "COMPACT-SUMMARY text"}})
    out.append({"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "SIDECHAIN"}]}})
    return out


class Project:
    def __init__(self, state=STATE):
        self.cfg = tempfile.mkdtemp()
        self.cwd = tempfile.mkdtemp()
        self.proj = os.path.join(self.cfg, "projects", "p")
        os.makedirs(self.proj)
        self.state = os.path.join(self.cwd, ".claude", "state.md")
        if state is not None:
            os.makedirs(os.path.dirname(self.state))
            open(self.state, "w").write(state)
        self.cur = self.transcript("cur00000-current", [], age=0)

    def transcript(self, sid, recs, age=3600, append=False):
        p = os.path.join(self.proj, sid + ".jsonl")
        with open(p, "a" if append else "w") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")
        t = time.time() - age
        os.utime(p, (t, t))
        return p

    def run(self, precompact=False, source="startup", env_extra=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("MIN_TOKENS_")}
        env.update(CLAUDE_CONFIG_DIR=self.cfg, MIN_TOKENS_NO_FORK="1", **(env_extra or {}))
        payload = {"session_id": "cur00000-current", "transcript_path": self.cur, "cwd": self.cwd,
                   "source": source, "trigger": "auto"}
        args = [sys.executable, HOOK] + (["--precompact"] if precompact else [])
        r = subprocess.run(args, input=json.dumps(payload), capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        return r.stdout

    def dumps(self):
        return sorted(glob.glob(os.path.join(self.cwd, ".claude", "threads", "*.md")))

    def text(self, sid):
        hit = [p for p in self.dumps() if p.endswith(sid[:8] + ".md")]
        return open(hit[0]).read() if hit else ""

    def flag(self):
        return os.path.exists(os.path.join(self.cfg, ".min-tokens-warned", "cur00000-current-recovered"))


# 1. An earlier thread that ended unsaved is dumped verbatim, prose only.
p = Project()
p.transcript("aaaaaaaa-prior", lines_for("A", 10))
p.run()
t = p.text("aaaaaaaa")
check("unsaved prior thread is dumped", "A prompt blk0" in t and "A reply blk9" in t, p.dumps())
check("no tool output, thinking, summary or sidechain",
      not any(x in t for x in ("BLOAT", "SECRET-THINKING", "COMPACT-SUMMARY", "SIDECHAIN")))
st = open(p.state).read()
check("state.md gets one pointer under Unverified",
      st.count("Unsaved thread prose") == 1 and st.index("Unsaved thread prose") > st.index("## Unverified")
      and st.index("Unsaved thread prose") < st.index("## Map"), st)
check("current session is told to re-read", p.flag())
check("existing state lines survive", "- something" in st and "## Now\nx" in st, st)

# 2. A thread that saved at the end leaves nothing unsaved: no dump.
p = Project()
p.transcript("bbbbbbbb-prior", lines_for("B", 10, save_at=9))
p.run()
check("thread saved at the end is not dumped", p.dumps() == [], p.dumps())
check("and state.md is untouched", open(p.state).read() == STATE)

# 3. Saved early, then kept working: dumped.
p = Project()
p.transcript("cccccccc-prior", lines_for("C", 10, save_at=2))
p.run()
check("saved early then kept working is dumped", "C reply blk9" in p.text("cccccccc"))

# 4. A thread touched in the last 5 minutes may still be open: deferred.
p = Project()
p.transcript("dddddddd-prior", lines_for("D", 10), age=30)
p.run()
check("live prior thread is deferred", p.dumps() == [])

# 5. Barely-started thread: below the floor, skipped.
p = Project()
p.transcript("eeeeeeee-prior", lines_for("E", 1)[:2])
p.run()
check("tiny unsaved tail is skipped", p.dumps() == [])

# 6. First run takes only the newest earlier thread, never the backlog.
p = Project()
p.transcript("ffffffff-old", lines_for("F", 10), age=7200)
p.transcript("gggggggg-new", lines_for("G", 10), age=3600)
p.run()
check("first run dumps the newest only", p.text("gggggggg") and not p.text("ffffffff"), p.dumps())

# 7. A thread that ends after the first run is picked up next time.
p.transcript("hhhhhhhh-later", lines_for("H", 10), age=600)
p.run()
check("later thread dumped on the next start", "H reply blk9" in p.text("hhhhhhhh"))

# 8. Re-running with nothing new writes nothing twice.
before = p.text("hhhhhhhh")
p.run()
check("no duplicate dump", p.text("hhhhhhhh") == before)
check("pointer is replaced, never accumulated", open(p.state).read().count("Unsaved thread prose") == 1)

# 9. A resumed thread appends only its new prose.
p.transcript("hhhhhhhh-later", lines_for("H", 6, start=10), age=400, append=True)
p.run()
t = p.text("hhhhhhhh")
check("resumed thread appends only the new part", t.count("H prompt blk0 ") == 1 and "H reply blk15" in t, t[-300:])

# 10. Mid-thread SessionStart sources never dump.
p = Project()
p.transcript("iiiiiiii-prior", lines_for("I", 10))
p.run(source="compact")
check("source=compact does nothing", p.dumps() == [])

# 11. No state.md: the project opted out.
p = Project(state=None)
p.transcript("jjjjjjjj-prior", lines_for("J", 10))
p.run()
check("no state.md, no threads dir", not os.path.exists(os.path.join(p.cwd, ".claude")))

# 12. Kill switches.
p = Project()
p.transcript("kkkkkkkk-prior", lines_for("K", 10))
p.run(env_extra={"MIN_TOKENS_NO_RECOVER": "1"})
check("env kill switch", p.dumps() == [])
open(os.path.join(p.cfg, ".min-tokens-off"), "w").close()
p.run()
check("off flag", p.dumps() == [])

# 13. A legacy file with no Unverified section gets one, at the end.
p = Project(state="# STATE old diary\nsome notes\n")
p.transcript("llllllll-prior", lines_for("L", 10))
p.run()
st = open(p.state).read()
check("legacy file keeps its text and gains the pointer",
      st.startswith("# STATE old diary\nsome notes\n") and st.rstrip().endswith("Grep before re-deriving past work."), st)

# 14. The retired v6 failure flag is cleared.
p = Project()
os.makedirs(os.path.join(p.cfg, ".min-tokens-warned"))
flag = os.path.join(p.cfg, ".min-tokens-warned", "recover-failing")
open(flag, "w").write("OAuth session expired")
p.run()
check("stale recover-failing flag removed", not os.path.exists(flag))

# 15. PreCompact: names the file for the summary and dumps the live thread.
p = Project()
p.cur = p.transcript("cur00000-current", lines_for("M", 5), age=0)
out = p.run(precompact=True)
t = p.text("cur00000")
check("precompact names the file in the summary instructions", ".claude/threads/" in out and "cur00000.md" in out, out)
check("precompact dumps the live thread", "M reply blk4" in t and "before auto compaction" in t, t[:200])
check("precompact sets the pointer", "Unsaved thread prose" in open(p.state).read())

# 16. A second compaction appends only what came after the first.
p.transcript("cur00000-current", lines_for("M", 3, start=5), age=0, append=True)
p.run(precompact=True)
t = p.text("cur00000")
check("second precompact appends only the new part", t.count("M prompt blk0 ") == 1 and "M reply blk7" in t)

# 17. A precompact before any start must not open the backlog at the next start.
p = Project()
p.transcript("nnnnnnnn-old", lines_for("N", 10), age=7200)
p.transcript("oooooooo-new", lines_for("O", 10), age=3600)
p.cur = p.transcript("cur00000-current", lines_for("Q", 3), age=0)
p.run(precompact=True)
p.run()
check("precompact first, then start: newest prior only", p.text("oooooooo") and not p.text("nnnnnnnn"), p.dumps())

# 18. PreCompact in a project without state.md says nothing.
p = Project(state=None)
check("precompact without state.md is silent", p.run(precompact=True) == "")

print(f"\n{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
