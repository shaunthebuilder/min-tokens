#!/usr/bin/env python3
"""Tests for hooks/state_tool.py: check, fix (move-only), migrate."""
import os, subprocess, sys, tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks", "state_tool.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  [{detail}]" if not cond and detail != "" else ""))
    if not cond:
        fails.append(name)


def run(cmd, path, *extra):
    r = subprocess.run([sys.executable, TOOL, cmd, path, *extra], capture_output=True, text=True,
                       cwd=os.path.dirname(os.path.dirname(path)))
    return r.returncode, r.stdout


def project(text):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, ".claude"))
    p = os.path.join(d, ".claude", "state.md")
    open(p, "w").write(text)
    return p, os.path.join(d, ".claude", "log.md")


GOOD = """# STATE: demo (updated 2099-01-01)
<!-- state v6 -->
## Goal
Ship the demo.
## Now
Builds and passes.
## Next
1. Release.
## Rejected
- Redis cache: adds a server for 3 ms.
"""
p, log = project(GOOD)
rc, out = run("check", p)
check("clean v6 file passes check", rc == 0 and "ok" in out, out)
rc, out = run("fix", p)
check("fix leaves a clean file byte-identical", open(p).read() == GOOD and not os.path.exists(log), out)

LONG = "- decided X because " + "evidence " * 80 + "END-OF-EVIDENCE"
OLD = ["- old decision %d: %s" % (i, "y" * 150) for i in range(20)]
BAD = (GOOD.replace("## Rejected", "## Decisions\n" + LONG + "\n" + "\n".join(OLD) + "\n## Rejected")
       + "## 2026-01-01: session diary\nDIARY-BODY line one\nDIARY-BODY line two\n"
       + "## Constraints & gotchas\n- gotcha one\n")
p, log = project(BAD)
rc, out = run("check", p)
check("check flags diary section", rc == 1 and "outside the schema" in out, out)
check("check flags long line", "over 300 chars" in out, out)
check("check flags section budget", "## Decisions is" in out, out)
rc, out = run("fix", p)
new, lg = open(p).read(), open(log).read()
check("fix: diary section moved verbatim to log", "DIARY-BODY line two" in lg and "DIARY-BODY" not in new)
check("fix: long line kept whole in log", LONG in lg)
check("fix: long line cut in state with pointer", "END-OF-EVIDENCE" not in new and "[full: log.md]" in new)
check("fix: conclusion of the long line stays", "- decided X because" in new)
check("fix: oldest entries shed first", "old decision 19" in lg and "old decision 0:" in new)
check("fix: v5 gotchas heading renamed", "## Gotchas\n- gotcha one" in new and "Constraints &" not in new)
check("fix: rejected approach stays resident", "Redis cache" in new)
check("fix: nothing lost (state + log >= original)", len(new) + len(lg) >= len(BAD), (len(new), len(lg), len(BAD)))
check("fix: every original line survives somewhere",
      all(l in new or l in lg for l in BAD.split("\n") if l.strip() and not l.startswith("## ")))
rc, out = run("check", p)
check("fixed file passes check", rc == 0, out)
rc, out = run("fix", p)
check("fix is idempotent", open(p).read() == new and open(log).read() == lg, out)

BIG = GOOD.replace("- Redis cache: adds a server for 3 ms.", "\n".join("- rejected %d: %s" % (i, "z" * 200) for i in range(12)))
p, log = project(BIG)
run("fix", p)
check("fix: pinned Rejected never shed to meet a budget", open(p).read().count("- rejected ") == 12)
rc, out = run("check", p)
check("check still reports the pinned overrun", rc == 1 and "## Rejected is" in out, out)

LEGACY = "# old\n## 2026-02-02 notes\n" + "\n".join("line %d" % i for i in range(50)) + "\n"
p, log = project(LEGACY)
rc, out = run("fix", p)
check("fix refuses a legacy file", rc == 2 and open(p).read() == LEGACY and not os.path.exists(log), out)
rc, out = run("check", p)
check("check names legacy format", rc == 1 and "legacy format" in out, out)
rc, out = run("migrate", p)
check("migrate archives the whole file verbatim", LEGACY.strip() in open(log).read())
check("migrate leaves state.md for the model to rewrite", open(p).read() == LEGACY)
check("migrate prints the schema", "## Unverified" in out, out[:200])

FENCE = GOOD.replace("## Next", "## Run\n```bash\n" + "make " + "x" * 400 + "\n```\n## Next")
p, log = project(FENCE)
rc, out = run("fix", p)
check("fenced commands are never cut", "x" * 400 in open(p).read(), out)

STALE = GOOD.replace("Builds and passes.", "2020-01-01 shipped 1.0.")
p, log = project(STALE)
rc, out = run("check", p)
check("check flags an old date in Now", rc == 1 and "days old" in out, out)

print("\n" + ("ALL PASS" if not fails else f"{len(fails)} FAILED: {fails}"))
sys.exit(1 if fails else 0)
