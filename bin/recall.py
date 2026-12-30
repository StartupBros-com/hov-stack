#!/usr/bin/env python3
"""Search this session's full transcript, including what compaction dropped.

  recall 'export folder' drive     any order, any case; passages with more of the words come first
  recall -u 'never email'          only what the user typed
  recall -n 20 -w 600 WORDS        more passages, wider passages

Prints short dated passages, never whole records. The transcript is found by CLAUDE_CODE_SESSION_ID;
name another with --transcript PATH. Exit 0: matches or none. Exit 2: no transcript."""
import argparse
import glob
import json
import math
import os
import re
import sys

SKIP_KEYS = {"signature", "data", "id", "tool_use_id", "type", "thinking"}
SECRET = re.compile(
    r"\b(?:sk|pk|rk)-(?:proj-|live-|test-|ant-)?[\w-]{16,}|\bgh[pousr]_\w{16,}|\bgithub_pat_\w{16,}"
    r"|\bxox[bpoa]-[\w-]{10,}|\bAKIA[0-9A-Z]{16}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----.*"
    r"|(?i:\bbearer\s+)[\w.~+/-]{16,}", re.DOTALL)
WEIGHT = {"summary": 0.6, "note": 0.6, "user": 1.15}  # the record outranks a retelling of it
ECHO_WEIGHT = 0.4  # an earlier lookup and what it printed: copies, never the source
RECALL_CALL = re.compile(r"(?:^|[\s;&|(/])recall(?:\.py)?\s")
MAX_HITS_SCANNED = 400  # per block: one huge file dump must not make a lookup slow


def leaves(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, list):
        for y in x:
            yield from leaves(y)
    elif isinstance(x, dict):
        for k, y in x.items():
            if k not in SKIP_KEYS:
                yield from leaves(y)


def find_transcript(env):
    sid = env.get("CLAUDE_CODE_SESSION_ID", "")
    if not re.fullmatch(r"[\w-]{8,64}", sid):
        return None
    root = env.get("CLAUDE_CONFIG_DIR") or os.path.join(env.get("HOME") or os.path.expanduser("~"), ".claude")
    # Never "the newest file in this folder": parallel sessions share a folder.
    return max(glob.glob(os.path.join(glob.escape(root), "projects", "*", sid + ".jsonl")), key=os.path.getmtime, default=None)


def kind_of(record, block):
    if record.get("isCompactSummary"):
        return "summary"
    if block.get("type") == "tool_result":
        return "result"
    if block.get("type") == "tool_use":
        return "tool call"
    if record["type"] == "user":
        return "note" if record.get("isMeta") else "user"
    return "you"


def blocks(path, terms):
    """(line number, time, kind, text, lowered text, terms found, is a copy) for each block holding a term."""
    needles = [t.encode() for t in terms]
    lookups = set()  # ids of earlier recall calls, to know their results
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
            if not isinstance(d, dict) or d.get("type") not in ("user", "assistant") or d.get("isSidechain"):
                continue
            content = (d.get("message") or {}).get("content")
            for b in content if isinstance(content, list) else [{"type": "text", "text": content}]:
                if not isinstance(b, dict) or b.get("type") == "thinking":
                    continue
                kind = kind_of(d, b)
                if kind == "tool call" and RECALL_CALL.search(str((b.get("input") or {}).get("command", ""))):
                    lookups.add(b.get("id"))
                copy = b.get("id") in lookups if kind == "tool call" else kind == "result" and b.get("tool_use_id") in lookups
                text = "\n".join(leaves(b.get("input") if kind == "tool call" else b))
                lowered = text.lower()
                if len(lowered) != len(text):  # a few letters change length in lower case, which would shift the passage
                    lowered = "".join(c.lower() if len(c.lower()) == 1 else c for c in text)
                hit = [t for t in terms if t in lowered]
                if hit:
                    yield n, (d.get("timestamp") or "")[:16], kind, text, lowered, hit, copy


def search(path, terms, user_only, width):
    rows = [r for r in blocks(path, terms) if not user_only or r[2] == "user"]
    freq = {t: sum(t in r[5] for r in rows) for t in terms}
    weight = {t: math.log(1 + len(rows) / (1 + freq[t])) for t in terms}
    out = []
    for n, when, kind, text, lowered, hit, copy in rows:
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
        # Redact before cutting, so a cut cannot leave half a secret that no longer looks like one.
        left = max(0, at - 200)
        around = SECRET.sub(lambda m: "[secret]".ljust(len(m[0]), "\0"), text[left:at + width + 200])
        passage = re.sub(r"\s+", " ", around[at - left:at - left + width].replace("\0", "")).strip()
        out.append((best * (ECHO_WEIGHT if copy else WEIGHT.get(kind, 1)), n, when, kind, passage))
    return sorted(out, key=lambda r: (-r[0], -r[1]))


def main(argv=None):
    p = argparse.ArgumentParser(prog="recall", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("words", nargs="+")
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
    found = search(path, terms, a.user, max(40, a.w))
    shown, seen = 0, set()
    for _, n, when, kind, passage in found:
        if passage[:120] in seen:
            continue
        seen.add(passage[:120])
        print(f"[{when} {kind}, line {n}] {passage}")
        shown += 1
        if shown >= a.n:
            break
    if not found:
        print("nothing in this transcript matches: " + " ".join(terms))
    elif len(found) > shown:
        print(f"({len(found)} matches; add words to narrow, or -n for more)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
