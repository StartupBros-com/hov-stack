"""Bounded two-grant reference check and fresh-process cost of reusing state."""

import json
import random
import subprocess
import sys
from collections import Counter
from itertools import combinations, product
from statistics import median
from time import perf_counter_ns

# Each word is a complete history for one single-use grant. Label these once,
# independently of the reducer. Interleaving another grant must not change them.
# C = confirmed, X = cancelled, B = began, U/A/Q = unchanged/applied/unknown.
READY = {"C", "CBU", "CBUBU"}
WORDS = (
    "C",
    "CX",
    "CB",
    "CBX",
    "CBXU",
    "CBXA",
    "CBA",
    "CBQ",
    "CBU",
    "CBUX",
    "CBUB",
    "CBUBU",
    "CBUBA",
)
ACTION = {
    "actor": "author",
    "op": "replace",
    "target": "scratch",
    "version": "r1",
    "payload": "v",
}


def emit(schedule):
    grants, attempts, events = {}, {}, []
    for seq, (who, symbol) in enumerate(schedule, 1):
        if symbol == "C":
            grants[who] = seq
            event = {"confirm": {"until": 55, "action": ACTION}}
        elif symbol == "B":
            attempts[who] = seq
            event = {"begin": {"grant": grants[who]}}
        elif symbol == "X":
            event = {"revoke": {"grant": grants[who]}}
        else:
            effect = {"U": "unchanged", "A": "applied", "Q": "unknown"}[symbol]
            event = {
                "receipt": {
                    "grant": grants[who],
                    "attempt": attempts[who],
                    "effect": effect,
                }
            }
        events.append({"seq": seq, "event": event})
    return events, grants


def trace(events, grant):
    return {
        "stream": "workspace",
        "through": len(events),
        "events": events,
        "query": {"grant": grant, "now": 54, "policy": "clear", "action": ACTION},
    }


def encode(row):
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


def call(binary, kind, data):
    return subprocess.run(
        [binary, kind], input=data, stdout=subprocess.PIPE, check=True
    ).stdout


def interleavings():
    for x, y in product(WORDS, repeat=2):
        size = len(x) + len(y)
        for left in combinations(range(size), len(x)):
            a, b = iter(x), iter(y)
            events, grants = emit(
                (0, next(a)) if i in left else (1, next(b)) for i in range(size)
            )
            for i, word in enumerate((x, y)):
                yield trace(events, grants[i]), word in READY


def verify(binary):
    counts: Counter[bool] = Counter()
    batch = list(interleavings())
    results = call(binary, "replay", b"".join(encode(d) for d, _ in batch)).splitlines()
    for (row, ready), raw in zip(batch, results, strict=True):
        answer = json.loads(raw)
        expected = {"matched": row["query"]["grant"]}
        if (ready and answer != expected) or (
            not ready and set(answer) != {"withheld"}
        ):
            raise RuntimeError((row, ready, answer))
        counts[ready] += 1
    print(
        f"two grants: correct matches={counts[True]} correct withholds={counts[False]}"
    )


def measure(binary):
    # No transcript padding. Time encoding, launch, stdin/out, decoding and exit.
    rng = random.Random(991)
    for size in (0, 8, 128, 1024):
        history, grants = emit(
            [(i, c) for i in range(size) for c in "CBA"] + [(size, "C")]
        )
        data = trace(history, grants[size])
        prefix = {key: val for key, val in data.items() if key != "query"}
        state = json.loads(call(binary, "checkpoint", encode(prefix)))
        resume = data | {"events": [], "checkpoint": state}
        arms = {"replay": data, "resume": resume, "checkpoint": prefix}
        times: dict[str, list[float]] = {tag: [] for tag in arms}
        for _ in range(101):
            for tag in rng.sample(list(arms), len(arms)):
                mode = "checkpoint" if tag == "checkpoint" else "replay"
                start = perf_counter_ns()
                answer = json.loads(call(binary, mode, encode(arms[tag])))
                times[tag].append((perf_counter_ns() - start) / 1e6)
                if answer != (
                    state if mode == "checkpoint" else {"matched": grants[size]}
                ):
                    raise RuntimeError(f"unexpected result: {tag}")
        print(
            f"closed={size} replay/resume bytes={len(encode(data))}/{len(encode(resume))}",
            "p50,p95 ms:",
            {
                tag: (round(median(v), 3), round(sorted(v)[95], 3))
                for tag, v in times.items()
            },
        )


if __name__ == "__main__":
    verify(sys.argv[1])
    measure(sys.argv[1])
