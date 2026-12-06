#!/usr/bin/env python3
"""min-tokens verbatim thread dump (v6.1). Replaces the `claude -p` recovery.

Writes the human prose of a thread (user prompts and assistant text, no tool
output, no thinking) to `.claude/threads/<date>-<sid8>.md`, append-only, with no
model call. Nothing is summarized, so nothing can be summarized away.

Two entry points:
  --precompact  PreCompact hook. Dumps the live thread's prose since its last
                dump, right before compaction summarizes it. Prints one line for
                the summary instructions (where the verbatim copy is), then forks
                so the 5s hook timeout never cuts a dump short.
  (default)     SessionStart, detached. For each earlier thread in this project
                that ended with unsaved prose (after its last state.md write),
                dumps the rest of it.

Either way, state.md gets ONE pointer line under `## Unverified`, replaced each
time, never accumulated.

Why the model path was retired (recover.log, 30 days to 2026-11-30): 21 runs,
21 rejected by the append-only floor, 0 written; 48 more failed because the
detached `claude -p` could not authenticate (OAuth expired). The v6 file is
archived at `.claude/notes/recover-v6.py` (this folder is not a git repo).

Opt-in is unchanged: a project without .claude/state.md gets nothing.
Every failure path is silent (exit 0) and leaves existing files intact.
"""
import sys, os, io, re, json, glob, time, fcntl, hashlib

CONFIG_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
OFF_FLAG = os.path.join(CONFIG_DIR, ".min-tokens-off")
WARN_DIR = os.path.join(CONFIG_DIR, ".min-tokens-warned")
LOG = os.path.join(WARN_DIR, "recover.log")

# A transcript touched this recently is assumed still open (or mid-turn).
QUIET_S = int(os.environ.get("MIN_TOKENS_RECOVER_QUIET_S", "300"))
# Thread-end dumps need this much unsaved prose; below it the thread ended saved.
MIN_BLOCKS = int(os.environ.get("MIN_TOKENS_RECOVER_MIN_BLOCKS", "4"))
MIN_CHARS = int(os.environ.get("MIN_TOKENS_RECOVER_MIN_CHARS", "2000"))
# One dump keeps at most this much prose (the tail: recent turns matter most).
MAX_CHARS = int(os.environ.get("MIN_TOKENS_RECOVER_MAX_CHARS", "400000"))
# Offsets older than this are forgotten.
KEEP_S = 30 * 86400
# Only startup/clear: on compact/resume we are mid-thread.
SOURCES = {"startup", "clear"}
POINTER = "- Unsaved thread prose, verbatim:"
STR_CONTENT = re.compile(rb'"content":\s*"')  # a typed prompt, not a tool_result list


def log(msg):
    try:
        os.makedirs(WARN_DIR, exist_ok=True)
        with open(LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def read_prose(path, offset):
    """Prose blocks after byte `offset`: (blocks, end_offset, index_after_last_save).

    tool_result blocks live inside `type:"user"` records and are ~98% of the
    bytes; the substring guard skips json.loads on them, which is what made a
    naive full parse take minutes on large transcripts.
    """
    blocks, after_save = [], 0
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    end = offset + len(data)
    if not data.endswith(b"\n"):  # a record still being written: leave it for next time
        cut = data.rfind(b"\n") + 1
        end, data = offset + cut, data[:cut]
    for raw in data.splitlines():
        if b'"text"' not in raw and not STR_CONTENT.search(raw) and b"state.md" not in raw:
            continue
        try:
            rec = json.loads(raw)
        except Exception:
            continue
        role = rec.get("type")
        if role not in ("user", "assistant") or rec.get("isSidechain") or rec.get("isMeta"):
            continue
        if rec.get("isCompactSummary"):
            continue
        content = (rec.get("message") or {}).get("content")
        if isinstance(content, str):
            if content.strip():
                blocks.append(f"**[{role}]** {content.strip()}")
        elif isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and (b.get("text") or "").strip():
                    blocks.append(f"**[{role}]** {b['text'].strip()}")
                elif b.get("type") == "tool_use":
                    fp = str((b.get("input") or {}).get("file_path") or "")
                    if fp.endswith(os.path.join(".claude", "state.md")):
                        after_save = len(blocks)
    return blocks, end, after_save


def thread_file(cwd, sid):
    d = os.path.join(cwd, ".claude", "threads")
    hit = sorted(glob.glob(os.path.join(d, f"*-{sid[:8]}.md")))
    return hit[0] if hit else os.path.join(d, f"{time.strftime('%Y-%m-%d')}-{sid[:8]}.md")


def lock(cwd):
    try:
        os.makedirs(WARN_DIR, exist_ok=True)
        key = hashlib.sha1(os.path.abspath(cwd).encode()).hexdigest()[:12]
        fd = open(os.path.join(WARN_DIR, f"recover-{key}.lock"), "w")
        fcntl.flock(fd, fcntl.LOCK_EX)  # dumps are quick: wait rather than skip
        return fd
    except Exception:
        return None


def load_index(cwd):
    try:
        return json.load(open(os.path.join(cwd, ".claude", "threads", ".offsets.json")))
    except Exception:
        return {"threads": {}}


def save_index(cwd, idx):
    now = time.time()
    idx["threads"] = {k: v for k, v in idx["threads"].items() if now - v.get("mtime", now) < KEEP_S}
    p = os.path.join(cwd, ".claude", "threads", ".offsets.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w") as f:
        json.dump(idx, f)
    os.replace(p + ".tmp", p)


def set_pointer(state_path, rel):
    """Replace (or add) the single pointer line under ## Unverified."""
    line = f"{POINTER} `{rel}` (newest; older ones beside it). Grep before re-deriving past work."
    with io.open(state_path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    lines = [l for l in lines if not l.startswith(POINTER)]
    try:
        i = next(n for n, l in enumerate(lines) if l.strip().lower() == "## unverified")
        lines.insert(i + 1, line)
    except StopIteration:
        lines += ["## Unverified", line]
    with io.open(state_path + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(state_path + ".tmp", state_path)


def dump(cwd, tp, sid, why, only_unsaved, idx):
    """Append this thread's new prose to its file. True if anything was written."""
    ent = idx["threads"].get(sid, {})
    size = os.path.getsize(tp)
    offset = ent.get("offset", 0)
    if offset > size:
        offset = 0  # transcript was replaced: start over
    blocks, end, after_save = read_prose(tp, offset)
    idx["threads"][sid] = {"offset": end, "mtime": os.path.getmtime(tp)}
    if only_unsaved:
        unsaved = blocks[after_save:]
        if len(unsaved) < MIN_BLOCKS and sum(map(len, unsaved)) < MIN_CHARS:
            return False
    if not blocks:
        return False
    text = "\n\n".join(blocks)
    if len(text) > MAX_CHARS:
        text = "[earlier turns omitted]\n\n" + text[-MAX_CHARS:]
    path = thread_file(cwd, sid)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with io.open(path, "a", encoding="utf-8") as f:
        if new:
            f.write(f"# Thread {sid} (verbatim prose, no tool output)\n")
        f.write(f"\n## {time.strftime('%Y-%m-%d %H:%M')} · {why}\n\n{text}\n")
    set_pointer(os.path.join(cwd, ".claude", "state.md"), os.path.relpath(path, cwd))
    log(f"dumped {len(blocks)} blocks / {len(text)} chars from {sid[:8]} ({why}) -> {path}")
    return True


def at_start(data):
    if data.get("source") and data["source"] not in SOURCES:
        return
    cwd, sid, tp = data.get("cwd") or os.getcwd(), data.get("session_id") or "", data.get("transcript_path") or ""
    proj = os.path.dirname(tp)
    if not os.path.isfile(os.path.join(cwd, ".claude", "state.md")) or not os.path.isdir(proj):
        return
    fd = lock(cwd)
    idx = load_index(cwd)
    now = time.time()
    prior = []
    for p in glob.glob(os.path.join(proj, "*.jsonl")):
        s = os.path.basename(p)[:-6]
        m = os.path.getmtime(p)
        if s == sid or now - m < QUIET_S:
            continue
        prior.append((m, s, p))
    if not prior:
        return
    if "since" not in idx:
        # First run in this project: only the newest earlier thread, never the backlog.
        idx["since"] = max(prior)[0] - 1
    wrote = False
    for m, s, p in sorted(prior):
        if m <= idx["since"] or m <= idx["threads"].get(s, {}).get("mtime", 0):
            continue
        wrote |= dump(cwd, p, s, "thread ended with unsaved prose", True, idx)
    save_index(cwd, idx)
    if wrote:
        try:
            open(os.path.join(WARN_DIR, f"{sid or 'unknown'}-recovered"), "w").close()
        except Exception:
            pass
    fd and fd.close()


def at_precompact(data):
    cwd, sid, tp = data.get("cwd") or os.getcwd(), data.get("session_id") or "", data.get("transcript_path") or ""
    if not sid or not tp or not os.path.exists(tp) or not os.path.isfile(os.path.join(cwd, ".claude", "state.md")):
        return
    rel = os.path.relpath(thread_file(cwd, sid), cwd)
    sys.stdout.write(f"\nThe verbatim prose of this thread up to now is being saved to `{rel}`. "
                     f"Name that path once in the summary, so later turns can grep it.\n")
    sys.stdout.flush()
    if os.environ.get("MIN_TOKENS_NO_FORK") != "1" and os.fork() > 0:
        return  # parent: let the hook finish inside its 5s
    if os.environ.get("MIN_TOKENS_NO_FORK") != "1":
        os.setsid()
        dn = os.open(os.devnull, os.O_RDWR)
        for fd_no in (0, 1, 2):
            os.dup2(dn, fd_no)
    fd = lock(cwd)
    idx = load_index(cwd)  # leaves "since" unset: at_start's first-run rule owns it
    dump(cwd, tp, sid, f"before {data.get('trigger') or 'auto'} compaction", False, idx)
    save_index(cwd, idx)
    fd and fd.close()


def main():
    if os.path.exists(OFF_FLAG) or os.environ.get("MIN_TOKENS_NO_RECOVER") or os.environ.get("MIN_TOKENS_CHILD"):
        return
    try:
        os.remove(os.path.join(WARN_DIR, "recover-failing"))  # v6 flag; nothing writes it now
    except OSError:
        pass
    data = json.loads(sys.stdin.read().lstrip("﻿") or "{}")
    if "--precompact" in sys.argv:
        at_precompact(data)
    else:
        at_start(data)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"error: {type(e).__name__}: {e}")
