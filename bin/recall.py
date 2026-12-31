#!/usr/bin/env python3
"""Search this session's full transcript, including what compaction dropped.

  recall 'export folder' drive     any order, any case; passages with more of the words come first
  recall -u 'never email'          only what the user typed
  recall -s WORDS                  the same as recall WORDS (see -s below)
  recall -n 20 -w 600 WORDS        more passages, wider passages

Prints short dated passages with known credential shapes masked, never whole records. The transcript is found by CLAUDE_CODE_SESSION_ID;
name another with --transcript PATH. Exit 0: matches or none. Exit 2: no transcript, or the masking
rules did not load."""
import argparse
import glob
import importlib.util
import json
import math
import os
import re
import sys

SKIP_KEYS = {"signature", "data", "id", "tool_use_id", "type", "thinking"}
# Text under any other key is read as "key: text", since the key can be all that marks a value as a password.
PLAIN_KEYS = {"text", "content", "command", "description", "prompt", "file_path", "path", "pattern", "query", "old_string", "new_string"}
# Messages the harness or another agent put in the user's place: the list in hooks/lib/compact-anchors.js.
NOT_TYPED = ("This session is being continued", "Caveat:", "[Request interrupted", "hov restarted this finished session")
WEIGHT = {"summary": 0.6, "note": 0.6, "user": 1.15}  # the record outranks a retelling of it
ECHO_WEIGHT = 0.4  # an earlier lookup and what it printed: copies, never the source
RUN = (r"""(?:\w+=\S*[ \t]+)*(?:timeout[ \t]+\S+[ \t]+)?(?:python3?[ \t]+(?:-\w+[ \t]+)*)?"""
       r"""(?:"(?:[^"\n]*/)?recall(?:\.py)?"|'(?:[^'\n]*/)?recall(?:\.py)?'|(?:[\w.~${}/@-]*/)?recall(?:\.py)?)\s""")
RECALL_CALL = re.compile(r"(?:^|[;&|(\n])[ \t]*" + RUN)
# The whole command is one lookup, so there is nothing else in it to find.
ONLY_RECALL = re.compile(r"(?:cd\s+\S+\s*&&\s*)?" + RUN + r"""(?:"[^"]*"|'[^']*'|[^"'`;&|<>()\n])*(?:2>(?:&1|/dev/null)\s*)?(?:\|\s*(?:head|tail)[\w\s-]*)?""")
MAX_HITS_SCANNED = 400  # per block: one huge file dump must not make a lookup slow


def load_redact():
    """The archive search's redactor: one list of credential shapes for the repo. The hov-recall plugin carries it as redact.py."""
    here = os.path.dirname(os.path.realpath(__file__))  # the installed command is a symlink
    rules = os.path.join(here, "redact.py")
    if not os.path.exists(rules):
        rules = os.path.join(os.path.dirname(here), "scripts", "session-search.py")
    name = "redact_for_recall"
    spec = importlib.util.spec_from_file_location(name, rules)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    if module.redaction_rules() is None:
        raise RuntimeError("the credential rules did not load")
    return module.redact


def leaves(x, key="text"):
    if isinstance(x, str):
        yield x if key in PLAIN_KEYS else f"{key}: {x}"
    elif isinstance(x, list):
        for y in x:
            yield from leaves(y, key)
    elif isinstance(x, dict):
        name = next((y for k, y in x.items() if k.lower() in ("name", "key") and isinstance(y, str)), key)
        for k, y in x.items():
            if k.lower() in ("value", "val"):  # {"name": "API_TOKEN", "value": ...} or {"password": {"value": ...}}
                yield from leaves(y, name)
            elif k not in SKIP_KEYS:
                yield from leaves(y, key if k in PLAIN_KEYS else k)


def find_transcript(env):
    sid = env.get("CLAUDE_CODE_SESSION_ID", "")
    if not re.fullmatch(r"[\w-]{8,64}", sid):
        return None
    root = env.get("CLAUDE_CONFIG_DIR") or os.path.join(env.get("HOME") or os.path.expanduser("~"), ".claude")
    # Never "the newest file in this folder": parallel sessions share a folder.
    return by_id(os.path.join(root, "projects"), sid)


def by_id(projects, sid):
    """A session's transcript. Its folder changes when the session moves to another worktree; its name does not."""
    return max(glob.glob(os.path.join(glob.escape(projects), "*", sid + ".jsonl")), key=os.path.getmtime, default=None)


def typed(record, text):
    """Whether the user typed this, rather than the harness or another agent."""
    origin = record.get("origin")
    if isinstance(origin, dict) and origin.get("kind") != "human":
        return False
    if record.get("promptSource") not in (None, "typed", "queued") or "toolUseResult" in record or "sourceToolAssistantUUID" in record:
        return False
    if any(record.get(k) for k in ("isMeta", "isReplay", "isSynthetic", "isInjected")):
        return False
    text = text.lstrip()
    if text.startswith("<"):  # the harness's own tags, a slash command the user typed, or markup they pasted
        command = text.startswith(("<command-name>", "<command-message>")) and re.search(r"<command-args>\s*[^\s<]", text)
        return bool(command) or isinstance(origin, dict)
    return not text.startswith(NOT_TYPED)


def kind_of(record, block, text):
    if record.get("isCompactSummary"):
        return "summary"
    if block.get("type") == "tool_result":
        return "result"
    if block.get("type") == "tool_use":
        return "tool call"
    if record["type"] == "user":
        return "user" if typed(record, text) else "note"
    return "you"


def content_of(d):
    """The record's content blocks; none for a record that holds no conversation."""
    if d.get("type") == "attachment":  # typed while the agent was working, and sometimes kept only here
        a = d.get("attachment")
        ours = isinstance(a, dict) and a.get("type") == "queued_command" and a.get("commandMode") == "prompt"
        if not ours or not isinstance(a.get("prompt"), str):
            return []
        d.update({k: a[k] for k in ("origin", "isMeta") if a.get(k) is not None}, type="user")
        return [{"type": "text", "text": a["prompt"]}]
    message = d.get("message")
    if d.get("type") not in ("user", "assistant") or not isinstance(message, dict):
        return []
    content = message.get("content")
    return content if isinstance(content, list) else [{"type": "text", "text": content}]


def holds(path, uuid):
    if not isinstance(uuid, str) or not re.fullmatch(r"[\w-]{8,64}", uuid):
        return False
    with open(path, "rb") as f:
        for line in f:
            if uuid.encode() in line and b"isCompactSummary" in line:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and d.get("uuid") == uuid and d.get("isCompactSummary"):
                    return True
    return False


def forked_from(path):
    """(parent transcript, when this one left it), or None. A session forked after a compaction starts at the summary, so
    what was dropped is only in the parent; Claude Code ends each summary with the name of the file it was made from."""
    with open(path, "rb") as f:
        for line in f:
            if b"isCompactSummary" not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict) or not d.get("isCompactSummary"):
                continue
            named = re.findall(r"read the full transcript at: .*?([\w-]{8,64})\.jsonl", "\n".join(leaves(content_of(d))))
            if not named or not d.get("timestamp"):
                return None
            parent = by_id(os.path.dirname(os.path.dirname(os.path.realpath(path))), named[-1])
            # A summary can quote another session's path. The real parent holds this same record.
            return (parent, str(d["timestamp"])) if parent and holds(parent, d.get("uuid")) else None
    return None


def history(path):
    """This transcript, then the ones it was forked from, each with the time after which it is another session's."""
    files = [(path, None)]
    while True:
        parent = forked_from(files[-1][0])
        if parent is None or os.path.basename(parent[0]) in [os.path.basename(p) for p, _ in files]:
            return files
        files.append(parent)


def blocks(path, terms, until=None):
    """(line number, time, kind, text, terms found, is a copy) for each block holding a term."""
    needles = [t.encode() for t in terms] + [b"recall", b"<bash-input>"]  # an earlier lookup has to be seen to know its result is a copy
    lookups = set()
    typed_lookup = False  # `! recall WORDS`: the command and what it printed are two messages in the user's place
    ascii_only = all(t.isascii() for t in terms)  # the file escapes other characters, so the byte filter would miss them
    with open(path, "rb") as f:
        for n, line in enumerate(f, 1):
            if ascii_only:
                low = line.lower()
                if not any(t in low for t in needles):
                    continue
            try:
                d = json.loads(line)
            except ValueError:
                continue  # the last line may be half written
            if not isinstance(d, dict) or d.get("isSidechain") or (until and str(d.get("timestamp") or "") > until):
                continue
            for b in content_of(d):
                if not isinstance(b, dict) or b.get("type") == "thinking":
                    continue
                is_call = b.get("type") == "tool_use"
                given = b.get("input") if is_call else None
                command = str(given.get("command", "")) if isinstance(given, dict) else ""
                said = b.get("text") if b.get("type") == "text" and isinstance(b.get("text"), str) else ""
                if said.startswith("<local-command-caveat>"):
                    continue
                if said.startswith("<bash-input>"):
                    command = said[len("<bash-input>"):].split("</bash-input>")[0]
                    typed_lookup = bool(RECALL_CALL.search(command))
                if RECALL_CALL.search(command):
                    lookups.add(str(b.get("id")))
                    if ONLY_RECALL.fullmatch(command.strip()):
                        continue  # the running command is in the transcript too, and would always find itself
                text = "\n".join(leaves(given if is_call else b))
                lowered = lower(text)
                hit = [t for t in terms if t in lowered]
                if hit:
                    copy = str(b.get("id" if is_call else "tool_use_id", "")) in lookups or (typed_lookup and said.startswith("<bash-stdout>"))
                    yield n, str(d.get("timestamp") or "")[:16], kind_of(d, b, text), text, hit, copy


def lower(text):
    lowered = text.lower()
    if len(lowered) != len(text):  # a few letters change length in lower case, which would shift the passage
        lowered = "".join(c.lower() if len(c.lower()) == 1 else c for c in text)
    return lowered


def best_window(text, hit, weight, width):
    """(score, start) of the stretch of `width` characters holding the most, and the rarest, of the words."""
    lowered = lower(text)
    pattern = re.compile("|".join(map(re.escape, sorted(hit, key=len, reverse=True))))
    best, at = -1.0, 0
    for i, m in enumerate(pattern.finditer(lowered)):
        if i >= MAX_HITS_SCANNED:
            break
        start = max(0, m.start() - width // 2)
        window = lowered[start:start + width]
        score = sum(weight[t] for t in hit if t in window)
        if score > best:
            best, at = score, start
    return best, at


def search(files, terms, user_only, width):
    rows = []
    for age, (path, until) in enumerate(files):
        name = f" of {os.path.basename(path)}" if age else ""
        rows += [((-age, r[0], name), *r[1:]) for r in blocks(path, terms, until) if not user_only or r[2] == "user"]
    freq = {t: sum(t in r[4] for r in rows) for t in terms}
    weight = {t: math.log(1 + len(rows) / (1 + freq[t])) for t in terms}
    ranked = []
    for at, when, kind, text, hit, copy in rows:
        best, _ = best_window(text, hit, weight, width)
        ranked.append((best * (ECHO_WEIGHT if copy else WEIGHT.get(kind, 1)), at, when, kind, text, hit))
    return sorted(ranked, key=lambda r: r[:2], reverse=True), weight


def passage(text, hit, weight, width, redact):
    """The best stretch of the block, cut only after the whole block is redacted: half a key no longer looks like one."""
    safe = redact(text)
    best, at = best_window(safe, hit, weight, width)
    if best < 0:
        return ""  # the words were inside a credential
    return re.sub(r"\s+", " ", safe[at:at + width]).strip().encode("utf-8", "replace").decode()


def main(argv=None):
    p = argparse.ArgumentParser(prog="recall", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("words", nargs="+")
    # Asked about `recall drive x`, Claude Code offers to allow only `recall drive *`; with a flag first, every `recall *`.
    p.add_argument("-s", "--search", action="store_true", help="everything in the session, as without it; one approval then covers every lookup")
    p.add_argument("-u", "--user", action="store_true", help="only messages the user typed")
    p.add_argument("-n", type=int, default=8, help="passages to print (default 8)")
    p.add_argument("-w", type=int, default=320, help="characters in a passage (default 320)")
    p.add_argument("--transcript", help="search this file instead")
    a = p.parse_args(argv)
    path = a.transcript or find_transcript(os.environ)
    if not path or not os.path.isfile(path):
        print("recall: no transcript for this session; name one with --transcript PATH", file=sys.stderr)
        return 2
    terms = list(dict.fromkeys(t.lower() for w in a.words for t in re.findall(r"[\w./:@#$~-]+", w)))
    if not terms:
        p.error("give at least one word")
    try:
        redact = load_redact()
    except (AssertionError, ImportError, OSError, RuntimeError, SyntaxError, AttributeError) as e:
        print(f"recall: cannot mask credentials, so nothing is shown ({e}); install recall again", file=sys.stderr)
        return 2
    width = max(40, a.w)
    found, weight = search(history(path), terms, a.user, width)
    shown, seen = 0, set()
    for _, (_, n, name), when, kind, text, hit in found:
        out = passage(text, hit, weight, width, redact)
        if not out or out[:120] in seen:
            continue
        seen.add(out[:120])
        print(f"[{when} {kind}, line {n}{name}] {out}")
        shown += 1
        if shown >= a.n:
            break
    if not shown:
        print("nothing in this transcript matches: " + " ".join(terms))
    elif len(found) > shown:
        print(f"({len(found)} matches; add words to narrow, or -n for more)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
