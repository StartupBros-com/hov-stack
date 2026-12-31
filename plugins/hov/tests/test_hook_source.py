"""Check the frequent hook's compile unit against the one standalone script."""
import ast
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/hov"
LAUNCHER = ROOT / "scripts/hov-hook.py"
EVENTS = ("PostToolUse", "UserPromptSubmit")


def unused_definitions(source):
    """Conservative reachability from main's exact hook branch, including all initialization."""
    tree = ast.parse(source)
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    branch = main.body[1]
    expected = ast.parse('len(raw_argv) == 2 and raw_argv[0] == "hook" and '
                         'raw_argv[1] in ("PostToolUse", "UserPromptSubmit")', mode="eval").body
    if not isinstance(branch, ast.If) or ast.dump(branch.test) != ast.dump(expected):
        raise ValueError("Check main's entry conditions before updating the hook")
    # Only the analysis ignores the general CLI parser. The actual code is unchanged.
    branch.orelse = []
    declarations = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    pending = [n for n in tree.body if isinstance(n, declarations)]
    roots = [n for n in tree.body if not isinstance(n, declarations)]
    needed = set()
    while roots:
        for root in roots:
            needed.update(n.id for n in ast.walk(root) if isinstance(n, ast.Name))
        roots = [n for n in pending if n.name in needed]
        pending = [n for n in pending if n.name not in needed]
    spans = []
    for node in pending:
        start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
        spans.append((start, node.end_lineno))
    return tuple(spans)


def update():
    source = SCRIPT.read_bytes()
    before, rest = LAUNCHER.read_text().split("\nSOURCE = ")
    _, after = rest.split("# End generated section.")
    spans = unused_definitions(source)
    rows = ["    " + ", ".join(map(str, spans[i:i+5])) + "," for i in range(0, len(spans), 5)]
    LAUNCHER.write_text(before + '\nSOURCE = "' + hashlib.sha256(source).hexdigest() + '"\nOMIT = (\n'
                        + "\n".join(rows) + "\n)\n# End generated section." + after)


class HookSource(unittest.TestCase):
    def test_index_matches_current_standalone_command(self):
        source = SCRIPT.read_bytes()
        hook = runpy.run_path(str(LAUNCHER))
        self.assertEqual(hook["SOURCE"], hashlib.sha256(source).hexdigest(),
                         "After editing scripts/hov run python3 -I tests/test_hook_source.py --update")
        self.assertEqual(hook["OMIT"], unused_definitions(source))
        for event in EVENTS:
            argv = ["hook", event]
            selected = hook["hook_source"](source, argv)
            self.assertLess(len(selected), len(source))
            self.assertEqual(source.count(b"\n"), selected.count(b"\n"))
            compile(selected, str(SCRIPT), "exec")
            self.assertEqual(hook["hook_source"](source + b"\n", argv), source + b"\n")
        for argv in ([], ["--help"], ["hook", "SessionStart"], ["hook", "PostToolUse", "--help"]):
            self.assertEqual(hook["hook_source"](source, argv), source)

    def test_packaged_hooks_claim_once_and_respect_permission_mode(self):
        # Import only during discovery: --update runs with -I and needs no test helpers.
        from test_hov import HovFixture, SID_A

        hooks = json.loads((ROOT / "hooks/hooks.json").read_bytes())["hooks"]
        for event in EVENTS:
            for mode in ("default", "bypassPermissions"):
                with self.subTest(event=event, mode=mode):
                    fixture = HovFixture()
                    fixture.setUp()
                    self.addCleanup(fixture.tearDown)
                    fixture.hov("send", "--as", "beta", "--to", "alpha", "only for alpha")
                    command = hooks[event][0]["hooks"][0]["command"]
                    env = dict(fixture.env, CLAUDE_PLUGIN_ROOT=str(ROOT), HOME=fixture.tmp.name)

                    def call(**extra):
                        payload = dict(session_id=SID_A, hook_event_name=event, permission_mode=mode, **extra)
                        result = subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload),
                                                text=True, env=env, capture_output=True, timeout=10)
                        self.assertEqual((result.returncode, result.stderr), (0, ""))
                        return result.stdout

                    self.assertEqual(call(agent_id="child"), "")
                    output = json.loads(call())["hookSpecificOutput"]
                    self.assertEqual(output["hookEventName"], event)
                    text = output["additionalContext"]
                    self.assertEqual("only for alpha" in text, mode == "default")
                    self.assertEqual('mode="count"' in text, mode == "bypassPermissions")
                    self.assertEqual(call(), "")
                    inbox = fixture.hov("inbox", "--as", "alpha", "--json")
                    self.assertEqual(json.loads(inbox.stdout)["count"], int(mode == "bypassPermissions"))

    def test_mismatched_sibling_runs_intact_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            launcher = Path(tmp) / LAUNCHER.name
            shutil.copyfile(LAUNCHER, launcher)
            # A stale index would silently drop this line.
            first_omission = runpy.run_path(str(launcher))["OMIT"][0][0]
            sibling = launcher.with_name("hov")
            sibling.write_bytes(b"\n" * first_omission + b'print("different version")\n')
            result = subprocess.run([sys.executable, "-I", str(launcher), "hook", EVENTS[0]],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "different version\n", ""))

    def test_manifest_only_routes_the_two_frequent_hooks(self):
        hooks = json.loads((ROOT / "hooks/hooks.json").read_bytes())["hooks"]
        routed = [event for event, groups in hooks.items() for group in groups
                  for hook in group["hooks"] if "scripts/hov-hook.py" in hook["command"]]
        self.assertCountEqual(routed, EVENTS)


if __name__ == "__main__":
    if sys.argv[1:] == ["--update"]:
        update()
    else:
        unittest.main()
