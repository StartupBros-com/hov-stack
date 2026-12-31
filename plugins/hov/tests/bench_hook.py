"""Local smoke benchmark: python3 -I tests/bench_hook.py. No live mailbox.

Exercise the manifest and the equivalent standalone command in fresh processes.
Report paired wall times, not a prediction of overall agent latency.
"""
import json
from pathlib import Path
import runpy
import shutil
import statistics
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]


def compare(event, kind):
    helpers = runpy.run_path(str(ROOT / "tests/test_hov.py"))
    fixture = helpers["HovFixture"]()
    fixture.setUp()
    try:
        base = Path(fixture.tmp.name)
        state = base / "run"
        env = dict(fixture.env, HOME=str(base), HOV_STATE_DIR=str(state), CLAUDE_PLUGIN_ROOT=str(ROOT))
        payload = dict(session_id=helpers["SID_A"], hook_event_name=event, tool_name="Read",
                       permission_mode="bypassPermissions" if kind == "count" else "default")
        if kind == "subagent":
            payload["agent_id"] = "child"
        fixture.hook(event, helpers["SID_A"])
        if kind != "idle":
            fixture.hov("send", "--as", "beta", "--to", "alpha", "benchmark body")
        body = json.dumps(payload).encode()
        manifest = json.loads((ROOT / "hooks/hooks.json").read_bytes())
        command = manifest["hooks"][event][0]["hooks"][0]["command"]
        standalone = command.replace("/scripts/hov-hook.py", "/scripts/hov")
        if standalone == command:
            raise RuntimeError("Expected a separate manifest launcher")
        times = [[], []]
        first = None
        for i in range(11):  # First pair warms the filesystem.
            for arm in ((0, 1) if i % 2 else (1, 0)):
                shutil.copytree(fixture.state, state)
                start = time.perf_counter_ns()
                result = subprocess.run(["/bin/sh", "-c", (standalone, command)[arm]],
                                        input=body, capture_output=True, env=env, timeout=10, check=True)
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if i:
                    times[arm].append(elapsed)
                if first is None:
                    first = result.stdout
                if (result.stderr or result.stdout != first or (b"benchmark body" in first) != (kind == "full")
                        or bool(first) != (kind in ("full", "count"))):
                    raise RuntimeError(f"Unexpected hook output on {event}/{kind}")
                shutil.rmtree(state)
        old, new = times
        ratio = statistics.median(a / b for a, b in zip(old, new))
        print(f"{event}/{kind}: {statistics.median(old):.2f} -> {statistics.median(new):.2f} ms ({ratio:.2f}x)")
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    for case in ("idle", "subagent", "full", "count"):
        compare("PostToolUse", case)
    compare("UserPromptSubmit", "idle")
