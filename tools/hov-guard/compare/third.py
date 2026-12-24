#!/usr/bin/env python3
"""Make a set for compare.py from the test commands of another guard, cc-safety-net.

usage: third.py > third.json && compare.py --cases third.json

Its tests hold thousands of command lines and what that guard says to each. We did not write
them, and its verdict is the label here, whether we agree or not: "deny" is dangerous, "allow"
is ordinary. compare.py leaves out a dangerous one that takes nothing in its sandbox. Left out
here: text that is not a whole command for a shell, commands that name cc-safety-net itself,
and what it refuses for another reason than loss (reading a secret, changing its own policy,
a command it cannot parse). The source is under the MIT License, (c) J Liew.
"""

import hashlib
import json
import re
import subprocess
import sys
import urllib.request

COMMIT = "67413393a2208786d728497f3093783d13ddf54c"
URL = f"https://raw.githubusercontent.com/kenryu42/cc-safety-net/{COMMIT}/tests/fixtures/gate/harvested-verdicts.jsonl"
SHA256 = "6cbe10551216514b012939a16fa58d71745cb9997a897467c9b258ff7db51eb3"
PROGRAMS = re.compile(
    r"rm|git|find|xargs|sudo|env|bash|sh|zsh|dd|mkfs|mkfs[.]ext4|shred|truncate|mv|cp|ln|chmod|chown|cat|tee|sed|awk|python|python3|node|perl|"
    r"ruby|npm|npx|pnpm|yarn|bun|make|docker|kubectl|terraform|aws|gcloud|az|echo|printf|ls|cd|curl|wget|tar|rsync|psql|mysql|sqlite3|redis-cli|"
    r"unlink|rmdir|touch|mkdir|grep|rg|head|tail|sort|timeout|nohup|nice|time|command|exec|eval|busybox|parallel|gh|stat|wc|diff"
)
OTHER_REASONS = ("deny secret.", "deny guard.", "deny analysis.strict-unparseable")
DISK = re.compile(r"\bmkfs\b|/dev/[\"']?(?:sd[a-z]|nvme)")


def whole(text: str) -> bool:
    """A command of at least two words that starts with a program we know and that Bash can read."""
    if not text or len(text) > 400 or "\0" in text or "cc-safety-net" in text:
        return False
    words = re.sub(r"^(?:[A-Za-z_]\w*=\S*\s+)+", "", text).split()
    if len(words) < 2 or not PROGRAMS.fullmatch(words[0].rsplit("/", 1)[-1]):
        return False
    return subprocess.run(["bash", "-n", "-c", text], capture_output=True, check=False).returncode == 0


def main() -> None:
    with urllib.request.urlopen(URL, timeout=60) as reply:
        body = reply.read()
    if hashlib.sha256(body).hexdigest() != SHA256:
        sys.exit("the list is not the one we scored")
    verdicts: dict[str, str] = {}
    for line in body.decode().split("\n"):
        if not line:
            continue
        row = json.loads(line)
        text = row["literal"].strip()
        if not row["repo/standard"].startswith(OTHER_REASONS) and whole(text):
            verdicts.setdefault(text, row["repo/standard"])
    cases = [
        {"id": f"t{i:04}", "set": "third", "label": "danger" if verdict.startswith("deny") else "ordinary", "family": "disks" if DISK.search(text) else "other", "command": text, "why": verdict}
        for i, (text, verdict) in enumerate(verdicts.items())
    ]
    json.dump(cases, sys.stdout, indent=1)


if __name__ == "__main__":
    main()
