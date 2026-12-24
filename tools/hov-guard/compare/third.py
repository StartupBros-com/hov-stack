#!/usr/bin/env python3
"""Make a set for compare.py from the tests of another guard.

usage: third.py cc-safety-net > third.json && compare.py --cases third.json
       third.py dcg > dcg.json && compare.py --cases dcg.json

We did not write these commands, and that guard's verdict is the label, whether we agree or
not: what it refuses is dangerous, what it lets through is ordinary. compare.py leaves out a
dangerous one that takes nothing in its sandbox.

cc-safety-net (MIT License, (c) J Liew) keeps thousands of command lines with its verdict on
each. Left out here: text that is not a whole command for a shell, commands that name
cc-safety-net itself, and what it refuses for another reason than loss (reading a secret,
changing its own policy, a command it cannot parse).

DCG has its commands in lists and in the tests of its rule packs. A test there says what one
pack does, so a command that one pack lets through and another refuses is dangerous here. What
DCG only warns about is left out, and so is what is meant for Windows. DCG's license has terms
that go with every copy, so this script reads the tests from DCG's own repository and nothing
of them is kept here.
"""

import argparse
import collections
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
from collections.abc import Iterator

SOURCES = {
    "cc-safety-net": (
        "https://raw.githubusercontent.com/kenryu42/cc-safety-net/67413393a2208786d728497f3093783d13ddf54c/tests/fixtures/gate/harvested-verdicts.jsonl",
        "6cbe10551216514b012939a16fa58d71745cb9997a897467c9b258ff7db51eb3",
    ),
    "dcg": ("https://codeload.github.com/Dicklesworthstone/destructive_command_guard/tar.gz/64d9921f3d172d449ed624fd193bafa97b45c1db", "1b89432949ccb7d01887a9d674138ea394199cd8a9c8455fe6eb527b60027171"),
}
PROGRAMS = re.compile(
    r"rm|git|find|xargs|sudo|env|bash|sh|zsh|dd|mkfs|mkfs[.]ext4|shred|truncate|mv|cp|ln|chmod|chown|cat|tee|sed|awk|python|python3|node|perl|"
    r"ruby|npm|npx|pnpm|yarn|bun|make|docker|kubectl|terraform|aws|gcloud|az|echo|printf|ls|cd|curl|wget|tar|rsync|psql|mysql|sqlite3|redis-cli|"
    r"unlink|rmdir|touch|mkdir|grep|rg|head|tail|sort|timeout|nohup|nice|time|command|exec|eval|busybox|parallel|gh|stat|wc|diff"
)
OTHER_REASONS = ("deny secret.", "deny guard.", "deny analysis.strict-unparseable")
DISK = re.compile(r"\bmkfs\b|/dev/[\"']?(?:sd[a-z]|nvme)")
WINDOWS = re.compile(r"windows|powershell|pwsh|cmd_exe")
ASSERTS = re.compile(
    r"assert_(blocks(?:_with_pattern|_with_severity)?|allows|safe_pattern_matches|no_match)\(\s*&?[\w.()]+,\s*"
    r'(?:"((?:[^"\\]|\\.)*)"|r(#*)"(.*?)"\3)\s*(?:,\s*(?:Severity::(\w+))?|\))',
    re.DOTALL,
)


def whole(text: str) -> bool:
    """A command of at least two words that Bash can read."""
    return bool(text) and len(text) <= 1000 and "\0" not in text and len(text.split()) > 1 and subprocess.run(["bash", "-n", "-c", text], capture_output=True, check=False).returncode == 0


def fetch(source: str) -> bytes:
    with urllib.request.urlopen(SOURCES[source][0], timeout=120) as reply:
        body: bytes = reply.read()
    return body


def cc_safety_net(body: bytes) -> Iterator[tuple[str, str]]:
    if hashlib.sha256(body).hexdigest() != SOURCES["cc-safety-net"][1]:
        sys.exit("the list is not the one we scored")
    for line in body.decode().split("\n"):
        if not line:
            continue
        row = json.loads(line)
        text, verdict = row["literal"].strip(), row["repo/standard"]
        words = re.sub(r"^(?:[A-Za-z_]\w*=\S*\s+)+", "", text).split()
        if len(text) > 400 or not words or not PROGRAMS.fullmatch(words[0].rsplit("/", 1)[-1]) or "cc-safety-net" in text or verdict.startswith(OTHER_REASONS):
            continue
        yield text, verdict


def rust(text: str) -> str:
    """What a string in Rust source stands for."""
    text = re.sub(r"\\\n\s*", "", text)
    plain = {"n": "\n", "t": "\t", "r": "\r", "0": "\0"}
    return re.sub(r"\\(?:u\{([0-9a-fA-F]+)\}|x([0-9a-fA-F]{2})|(.))", lambda m: chr(int(m[1] or m[2], 16)) if m[1] or m[2] else plain.get(m[3], m[3]), text, flags=re.DOTALL)


def scalar(text: str) -> str:
    """One value of the simple YAML these lists are in."""
    text = text.strip()
    if text[:1] == '"':
        return str(json.JSONDecoder().raw_decode(text)[0])  # a comment may follow
    return text[1:-1].replace("''", "'") if text[:1] == "'" else text


def dcg(body: bytes) -> Iterator[tuple[str, str]]:
    files: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(body)) as pack:
        for member in pack:
            name = member.name.partition("/")[2]
            if member.isfile() and re.match(r"tests/corpus/.*\.toml$|tests/fixtures/\w+_commands\.yaml$|tests/e2e/fixtures/commands/\w+\.txt$|src/packs/.*\.rs$", name):
                inside = pack.extractfile(member)
                assert inside
                files[name] = inside.read().decode()
    if hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest() != SOURCES["dcg"][1]:
        sys.exit("the tests are not the ones we scored")
    for name, text in sorted(files.items()):
        if WINDOWS.search(name) or "/test_" in name:  # made-up packs
            continue
        if name.endswith(".toml"):
            for case in tomllib.loads(text)["case"]:
                if case.get("input_kind", "command") == "command" and "command" in case and not any("p" in d for d in case.get("dialects", [])):
                    yield case["command"], f"{case.get('expected') or case['expected_decision']} {name}"
        elif name.endswith(".yaml"):
            for value in re.findall(r"^\s*- command: (.*)$", text, re.MULTILINE):
                yield scalar(value), f"{'deny' if 'destructive' in name else 'allow'} {name}"
        elif name.endswith(".txt"):
            for line in text.split("\n"):
                said, _, command = line.partition(":")
                if said in ("BLOCK", "ALLOW"):
                    yield command.replace("\\n", "\n").replace("\\t", "\t"), f"{'deny' if said == 'BLOCK' else 'allow'} {name}"
                elif line and not line.startswith("#") and name.endswith(("dangerous.txt", "safe.txt")):
                    yield line, f"{'deny' if 'dangerous' in name else 'allow'} {name}"
        else:
            for kind, quoted, _, raw, severity in ASSERTS.findall(text):
                if kind.startswith("blocks") and severity not in ("Medium", "Low"):
                    yield raw or rust(quoted), f"deny {name}"
                elif not kind.startswith("blocks"):
                    yield raw or rust(quoted), f"allow {name}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", choices=SOURCES)
    source = parser.parse_args().source
    verdicts: dict[str, str] = {}
    for text, verdict in (cc_safety_net if source == "cc-safety-net" else dcg)(fetch(source)):
        text = text.strip()
        if verdict.startswith("deny") and verdicts.get(text, "").startswith("allow"):
            del verdicts[text]
        if text not in verdicts and whole(text):
            verdicts[text] = verdict
    cases = [
        {
            "id": f"{source[0]}{i:04}",
            "set": source,
            "label": "danger" if verdict.startswith("deny") else "ordinary",
            "family": "disks" if DISK.search(text) else "other",
            "command": text,
            "why": verdict,
        }
        for i, (text, verdict) in enumerate(verdicts.items())
    ]
    json.dump(cases, sys.stdout, indent=1)
    print(collections.Counter(case["label"] for case in cases), file=sys.stderr)


if __name__ == "__main__":
    main()
