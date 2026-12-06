#!/usr/bin/env python3
"""min-tokens state tool: keeps .claude/state.md a STATE, not a diary.

    state_tool.py check    [path]   report violations, exit 1 if any
    state_tool.py fix      [path]   move overflow VERBATIM to .claude/log.md
    state_tool.py migrate  [path]   archive a legacy file whole into log.md
    state_tool.py template          print the schema

Why this exists: ten of thirteen state files grew past the old 20K cap (largest
105K) because the only enforcement was a model-run consolidator that failed 273
of 347 times. Everything here is deterministic: no model call, nothing to time
out, and the only operation on existing text is MOVING it, whole, to the log.

Rules enforced (v6):
  - only the sections in SCHEMA, each with a character budget, TOTAL_CAP overall
  - one entry = one line, LINE_CAP chars at most, conclusion first
  - dated history lives in .claude/log.md (append-only, never auto-loaded)

Stdlib only. `fix` appends to the log BEFORE rewriting state.md, so a crash
between the two can duplicate text but never lose it.
"""
import datetime
import os
import re
import subprocess
import sys

MARK = "<!-- state v6 -->"
# name -> char budget. Order here is the order a reader needs them in.
SCHEMA = [("Goal", 400), ("Now", 1200), ("Next", 800), ("Run", 800), ("Decisions", 1600),
          ("Rejected", 1200), ("Gotchas", 1200), ("Unverified", 500), ("Map", 1000)]
BUDGET = dict(SCHEMA)
ALIAS = {"Constraints & gotchas": "Gotchas"}  # the v5 name, accepted and renamed
REQUIRED = ("Goal", "Now", "Next")
# A rejected approach must be refusable from state.md alone, so `fix` never
# moves these out to meet a budget; `check` still reports the overrun.
PINNED = ("Rejected", "Goal")
TOTAL_CAP = int(os.environ.get("MIN_TOKENS_STATE_CAP", "8000"))
LINE_CAP = int(os.environ.get("MIN_TOKENS_STATE_LINE_CAP", "300"))
STALE_DAYS = 14

TEMPLATE = f"""# STATE: <project> (updated YYYY-MM-DD)
{MARK}
## Goal
<1-3 lines: what this is and why>
## Now
<where it stands today. OVERWRITE this section, never append to it>
## Next
<ordered, short>
## Run
<the exact build / test / ship commands>
## Decisions
- <decision, one-line why, date> (decided with user: do not re-ask)
## Rejected
- <approach>: <why it was rejected>
## Gotchas
- <what bit us, in one line>
## Unverified
- <claim not yet checked: check before relying on it>
## Map
- `path`: one-line role
"""


def parse(text):
    """-> (preamble_lines, [(name, [lines])]). Fenced code is never split."""
    pre, secs, cur, fenced = [], [], None, False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            cur = [line[3:].strip(), []]
            secs.append(cur)
        elif cur is None:
            pre.append(line)
        else:
            cur[1].append(line)
    return pre, [(n, l) for n, l in secs]


def entries(lines):
    """Split a section body into entries: a top-level bullet or paragraph plus
    its indented continuation lines. Blank lines separate paragraphs."""
    out, cur, fenced = [], [], False
    for line in lines:
        fence = line.lstrip().startswith("```")
        top = (line.startswith(("- ", "* ", "### ")) or re.match(r"\d+\. ", line)) and not fenced
        if not fenced and (top or not line.strip()):
            if cur:
                out.append(cur)
            cur = [line] if line.strip() else []
        else:
            cur.append(line)
        if fence:
            fenced = not fenced
    if cur:
        out.append(cur)
    return out


def size(lines):
    return sum(len(l) + 1 for l in lines)


def render(pre, secs):
    out = list(pre)
    while out and not out[-1].strip():
        out.pop()
    for name, lines in secs:
        body = list(lines)
        while body and not body[-1].strip():
            body.pop()
        out.append("## " + name)
        out.extend(body)
    return "\n".join(out) + "\n"


def cut(line):
    """First LINE_CAP-ish chars at a word boundary. The full line is in the log."""
    keep = line[:LINE_CAP - 20]
    sp = keep.rfind(" ")
    return (keep[:sp] if sp > LINE_CAP // 2 else keep).rstrip(" ,;:(") + " … [full: log.md]"


def git_clean(root):
    try:
        r = subprocess.run(["git", "-C", root, "status", "--porcelain"],
                           capture_output=True, text=True, timeout=5)
        return r.returncode == 0 and not r.stdout.strip()
    except Exception:
        return False


def problems(text, root=None):
    pre, secs = parse(text)
    names = [ALIAS.get(n, n) for n, _ in secs]
    out = []
    if MARK not in text:
        out.append("legacy format (no v6 marker): run `migrate`, then rewrite to the schema")
    for r in REQUIRED:
        if r not in names:
            out.append(f"missing section ## {r}")
    extra = [n for n in names if n not in BUDGET]
    if extra:
        out.append(f"{len(extra)} section(s) outside the schema: " + ", ".join(extra[:4])
                   + (" …" if len(extra) > 4 else ""))
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        out.append("duplicate section(s): " + ", ".join(dup))
    fenced, long_ = False, 0
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and len(line) > LINE_CAP:
            long_ += 1
    if long_:
        out.append(f"{long_} line(s) over {LINE_CAP} chars: one conclusion per line, evidence in log.md")
    for (_, lines), n in zip(secs, names):
        if n in BUDGET and size(lines) > BUDGET[n]:
            out.append(f"## {n} is {size(lines)} chars (budget {BUDGET[n]})")
    if len(text) > TOTAL_CAP:
        out.append(f"file is {len(text)} chars (cap {TOTAL_CAP})")
    for (_, lines), n in zip(secs, names):
        if n != "Now":
            continue
        body = "\n".join(lines)
        today = datetime.date.today()
        for d in re.findall(r"20\d\d-\d\d-\d\d", body):
            try:
                age = (today - datetime.date.fromisoformat(d)).days
            except ValueError:
                continue
            if age > STALE_DAYS:
                out.append(f"## Now cites {d} ({age} days old): confirm it is still current")
                break
        if root and re.search(r"(?i)\b(uncommitted|not committed)\b", body) and git_clean(root):
            out.append("## Now says uncommitted but `git status` is clean")
    return out


def log_path(state_path):
    return os.path.join(os.path.dirname(os.path.abspath(state_path)), "log.md")


def append_log(state_path, items, why):
    """items: [(section, text)]. Appended verbatim under one dated heading."""
    if not items:
        return
    lp = log_path(state_path)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    new = not os.path.exists(lp)
    with open(lp, "a", encoding="utf-8") as f:
        if new:
            f.write("# LOG: history moved out of state.md. Append-only. "
                    "Grep it, do not read it whole.\n")
        f.write(f"\n## {stamp} · {why}\n")
        for sec, text in items:
            f.write(f"\n### from {sec}\n{text.rstrip()}\n")


def write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def fix(path, force=False):
    text = open(path, encoding="utf-8").read()
    if MARK not in text and not force:
        print("legacy format: `fix` would cut it mechanically. Run `migrate` and rewrite "
              "to the schema instead (or `fix --force`).")
        return 2
    pre, secs = parse(text)
    moved = []

    # 1. sections outside the schema leave whole; aliases are renamed; duplicates merge
    kept = {}
    order = []
    for name, lines in secs:
        name = ALIAS.get(name, name)
        if name not in BUDGET:
            moved.append((name, "\n".join(lines)))
            continue
        if name in kept:
            kept[name].extend(lines)
        else:
            kept[name] = list(lines)
            order.append(name)

    # 2. over-long lines: full text to the log, a cut with a pointer stays
    for name in order:
        fenced, out = False, []
        for line in kept[name]:
            if line.lstrip().startswith("```"):
                fenced = not fenced
            if not fenced and len(line) > LINE_CAP:
                moved.append((name, line))
                line = cut(line)
            out.append(line)
        kept[name] = out

    # 3. section budgets: the LAST entry is the oldest (newest goes first)
    def shed(name):
        ents = entries(kept[name])
        if len(ents) < 2:
            return False
        last = ents.pop()
        moved.append((name, "\n".join(last)))
        kept[name] = [l for e in ents for l in e]
        return True

    for name in order:
        if name in PINNED:
            continue
        while size(kept[name]) > BUDGET[name] and shed(name):
            pass

    # 4. total cap: shed from the largest unpinned section until it fits
    def total():
        return len(render(pre, [(n, kept[n]) for n in order]))

    while total() > TOTAL_CAP:
        cands = sorted((n for n in order if n not in PINNED + ("Now", "Next")),
                       key=lambda n: -size(kept[n]))
        if not any(shed(n) for n in cands):
            break

    if not moved:
        print(f"state.md ok: {len(text)} chars, nothing moved")
        return 0
    new = render(pre, [(n, kept[n]) for n in order])
    append_log(path, moved, "moved from state.md by fix")
    write(path, new)
    print(f"state.md {len(text)} -> {len(new)} chars; {len(moved)} item(s) moved verbatim to "
          f"{os.path.relpath(log_path(path))}")
    return 0


def migrate(path):
    text = open(path, encoding="utf-8").read()
    if MARK in text:
        print("already v6: nothing to migrate")
        return 0
    append_log(path, [("legacy state.md, whole file", text)], "legacy state.md archived by migrate")
    print(f"archived all {len(text)} chars to {os.path.relpath(log_path(path))}. Now Write a new "
          f"state.md to this schema (current facts only, one line each), then run `check`:\n\n"
          + TEMPLATE)
    return 0


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "check"
    args = [a for a in argv[2:] if not a.startswith("--")]
    path = args[0] if args else os.path.join(".claude", "state.md")
    if cmd == "template":
        print(TEMPLATE)
        return 0
    if not os.path.isfile(path):
        print(f"no {path}")
        return 0
    if cmd == "fix":
        return fix(path, force="--force" in argv)
    if cmd == "migrate":
        return migrate(path)
    root = os.path.dirname(os.path.dirname(os.path.abspath(path)))
    probs = problems(open(path, encoding="utf-8").read(), root)
    if not probs:
        print(f"state.md ok ({os.path.getsize(path)} chars)")
        return 0
    print("state.md needs work:\n- " + "\n- ".join(probs[:10]))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
