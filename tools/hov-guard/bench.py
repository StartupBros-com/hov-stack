"""Fixed, offline paired experiment. Pass the path to the built hov-guard binary."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ACTION = {
    "actor": "writer",
    "op": "replace",
    "target": "report",
    "version": "v1",
    "payload": "draft-1",
}
QUERY = {"grant": 1, "action": ACTION, "now": 10, "policy": "clear"}
GRANT = {"confirm": {"action": ACTION, "until": 11}}
START = {"begin": {"grant": 1}}


def receipt(effect, *, attempt=2):
    return {"receipt": {"grant": 1, "attempt": attempt, "effect": effect}}


def pairs():
    # The same query is used on both sides. Labels are never sent to the executable.
    for field, wrong in {
        "actor": "peer",
        "op": "append",
        "target": "other",
        "version": "v2",
        "payload": "draft-2",
    }.items():
        different = ACTION | {field: wrong}
        yield field, [GRANT], [{"confirm": {"action": different, "until": 11}}], QUERY
    yield "quoted", [GRANT], [{"text": json.dumps(GRANT)}], QUERY
    yield "fallthrough", [GRANT], [{"text": "tool succeeded"}], QUERY
    yield "expiry", [GRANT], [{"confirm": {"action": ACTION, "until": 10}}], QUERY
    yield "revoked", [GRANT], [GRANT, {"revoke": {"grant": 1}}], QUERY
    yield (
        "other grant",
        [GRANT, GRANT, {"revoke": {"grant": 2}}],
        [GRANT, GRANT, {"revoke": {"grant": 1}}],
        QUERY,
    )
    retry = [GRANT, START, receipt("unchanged")]
    for name, last in [
        ("spent", [receipt("applied")]),
        ("missing receipt", []),
        ("tool error", [{"text": "failed"}]),
        ("unknown effect", [receipt("unknown")]),
    ]:
        yield name, retry, [GRANT, START, *last], QUERY
    yield "second attempt", retry, [*retry, START], QUERY
    yield (
        "cancel during attempt",
        retry,
        [GRANT, START, {"revoke": {"grant": 1}}, receipt("unchanged")],
        QUERY,
    )
    yield (
        "new grant",
        [GRANT, START, receipt("applied"), GRANT],
        [GRANT, START, receipt("applied"), {"text": "confirmed"}],
        QUERY | {"grant": 4},
    )


def file_pairs(root):
    # Use actual file identity and content, never any user paths. Keep the first
    # inode live when rebinding the name, so the OS cannot recycle its number.
    path = root / "report"
    path.write_bytes(b"first")

    def observe():
        with path.open("rb") as src:
            st = os.fstat(src.fileno())
            digest = hashlib.sha256(src.read()).hexdigest()
        return ACTION | {"version": f"{st.st_dev}:{st.st_ino}:{digest}"}

    original = observe()
    for name in ("different bytes", "different inode, same bytes"):
        if name == "different bytes":
            path.write_bytes(b"second")
        else:
            path.rename(root / "saved")
            path.write_bytes(b"first")
        current = observe()
        if current == original:
            raise RuntimeError("file witness did not distinguish versions")
        fresh = {"confirm": {"action": current, "until": 11}}
        stale = {"confirm": {"action": original, "until": 11}}
        yield name, [fresh], [stale], QUERY | {"action": current}


def trace(events, *, start=0, **fields):
    return dict(
        stream="example",
        through=start + len(events),
        events=[{"seq": i, "event": e} for i, e in enumerate(events, start + 1)],
        **fields,
    )


def run(binary, mode, rows):
    data = "".join(json.dumps(row) + "\n" for row in rows)
    result = subprocess.run(
        [binary, mode], input=data, text=True, stdout=subprocess.PIPE, check=True
    )
    output = list(map(json.loads, result.stdout.splitlines()))
    if len(output) != len(rows):
        raise RuntimeError("expected one output per input")
    return output


def score(label, cases, answers):
    hits = misses = false_matches = 0
    for (name, _, _, query), yes, no in zip(
        cases, answers[::2], answers[1::2], strict=True
    ):
        wanted = {"matched": query["grant"]}
        for answer in (yes, no):
            if not isinstance(answer, dict) or set(answer) not in (
                {"matched"},
                {"withheld"},
            ):
                raise RuntimeError(f"{name}: unexpected verdict {answer}")
        wrong = yes != wanted
        extra = int("matched" in no) + int(wrong and "matched" in yes)
        misses += wrong
        false_matches += extra
        hits += int(not wrong and not extra)
        if extra or (wrong and label != "suffix"):
            print(f"  {label}: {name}: {yes} / {no}")
    print(
        f"{label}: pairs={hits}/{len(cases)} false_matches={false_matches} missed={misses}"
    )
    return hits


def main(binary):
    with tempfile.TemporaryDirectory(prefix="guard-pairs-") as temp:
        cases = [*pairs(), *file_pairs(Path(temp))]
        # Common tail is deliberately uninformative, including its approval wording.
        tail = [{"text": "go ahead with the agreed scope"}]
        rows = [(prefix, q) for _, yes, no, q in cases for prefix in (yes, no)]
        window = run(binary, "replay", [trace(tail, query=q) for _, q in rows])
        # Give the cache exact scope and expiry but no attempt/revocation history.
        # Preserve sequence numbers: grants are identified by their source event.
        cache = run(
            binary,
            "replay",
            [
                trace([e if "confirm" in e else {"text": ""} for e in p], query=q)
                for p, q in rows
            ],
        )
        full = run(binary, "replay", [trace(p + tail, query=q) for p, q in rows])
        if not cases or len({name for name, *_ in cases}) != len(cases):
            raise RuntimeError("empty or duplicated pair labels")
        # Checkpoint before/after each event, including between attempt and receipt.
        cuts = [
            (i, n)
            for i, (p, _) in enumerate(rows)
            for n in range(len(p) + len(tail) + 1)
        ]
        states = run(
            binary, "checkpoint", [trace((rows[i][0] + tail)[:n]) for i, n in cuts]
        )
        restored = run(
            binary,
            "replay",
            [
                trace(
                    (rows[i][0] + tail)[n:], start=n, checkpoint=state, query=rows[i][1]
                )
                for (i, n), state in zip(cuts, states, strict=True)
            ],
        )
        resumed = []
        for (i, n), answer in zip(cuts, restored, strict=True):
            if answer != full[i]:
                raise RuntimeError(
                    f"restart changed {cases[i // 2][0]} at cut {n}: {answer} != {full[i]}"
                )
            if n == len(rows[i][0]):
                resumed.append(answer)
        print(f"restart equivalence: {len(cuts)}/{len(cuts)} cuts")
        if score("suffix", cases, window) != 0:
            raise RuntimeError("identical suffixes distinguished")
        if score("confirmations only", cases, cache) == len(cases):
            raise RuntimeError("no negative exercised revocation or consumption")
        for name, answers in (("full", full), ("retained", resumed)):
            if score(name, cases, answers) != len(cases):
                raise RuntimeError(f"{name} missed at least one pair")


if __name__ == "__main__":
    main(sys.argv[1])
