#!/usr/bin/env python3
"""scripts/comment-check.py and scripts/comment-check-hook.sh, on synthetic repositories.

A fake `claude` (COMMENT_CHECK_CLAUDE) stands in for the model: it labels each unit from a
keyword in its text and logs its argv and environment, so these tests pin the extractor, the
tool-directive filter, the flag rule, chunking, the isolation flags and every hook path. A fake
`gh` (COMMENT_CHECK_GH) answers `pr view` with the checkout's HEAD unless a test names a head. The
labeller's quality is not measured here; that needs real comments with audited verdicts and
runs against the real model (`--label`, issue #895).
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "comment-check.py"
GATE = ROOT / "scripts" / "comment-check-hook.sh"

FAKE = f"""#!{sys.executable}
import json, os, sys, time
log = os.environ.get("FAKE_CLAUDE_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({{"args": sys.argv[1:], "mds": os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS")}}) + "\\n")
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
if mode == "fail":
    print("boom", file=sys.stderr)
    sys.exit(1)
if mode == "hang":
    time.sleep(60)
units = json.loads(sys.stdin.read().split("Units:\\n", 1)[1])
labels = []
for u in units:
    t = u["text"]
    if mode == "drop" and "vendor" in t:
        continue
    lab = "D"
    if "increment" in t:
        lab = "T"
    elif "used to" in t:
        lab = "H"
    elif "=====" in t or "SECTION" in t:
        lab = "S"
    elif "old_call(" in t:
        lab = "X"
    elif "TODO" in t:
        lab = "E"
    labels.append({{"id": u["id"], "label": lab, "ticket": "#" in t}})
print(json.dumps({{"subtype": "success", "is_error": False, "total_cost_usd": 0.001,
                  "modelUsage": {{"fake-model": {{}}}}, "structured_output": {{"labels": labels}}}}))
"""

FAKE_GH = f"""#!{sys.executable}
import json, os, subprocess, sys
log = os.environ.get("FAKE_GH_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps(sys.argv[1:]) + "\\n")
mode = os.environ.get("FAKE_GH_MODE", "ok")
if mode != "fail" and sys.argv[1:3] == ["pr", "list"]:
    merged = os.environ.get("FAKE_GH_MERGED_HEAD")
    if not merged or sys.argv[3:9] != ["--repo", "acme/widget", "--head", "feature", "--state", "merged"]:
        print("[]")
        sys.exit(0)
    print(json.dumps([{{"number": 7, "headRefOid": merged,
                       "mergedAt": os.environ.get("FAKE_GH_MERGED_AT", "2999-01-01T00:00:00Z")}}]))
    sys.exit(0)
if mode == "fail" or sys.argv[1:3] != ["pr", "view"] or sys.argv[4:] != ["--json", "headRefOid,baseRefName"]:
    print("boom", file=sys.stderr)
    sys.exit(1)
if mode == "junk":
    print("not json")
    sys.exit(0)
head = os.environ.get("FAKE_GH_HEAD") or subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                                                       text=True, check=True).stdout.strip()
print(json.dumps({{"headRefOid": head, "baseRefName": os.environ.get("FAKE_GH_BASE", "main")}}))
"""

FILES = {
    "app.py": """\
        import os  # noqa: F401
        # increment the counter
        count = 0
        # The vendor drops the first request after idle, so send twice.
        send()
        x = "# not a comment"
        y = 1  # used to be 2 before the refactor
        """,
    "web.ts": """\
        // ===== helpers =====
        export function f() {
          // TODO fix this later
          let a = 1;
          // TODO(#12) drop once the API ships v2
          const url = "http://example.com";
          // eslint-disable-next-line no-console
          console.log(a, url);
        }
        /* SPDX-License-Identifier: MIT */
        """,
    "schema.sql": """\
        -- increment the version
        UPDATE meta SET v = v + 1;
        """,
    "vendor/lib.js": "// increment\nvar x = 1;\n",
    "types.d.ts": "// increment\nexport type X = number;\n",
}


def load_module():
    spec = importlib.util.spec_from_file_location("cc", SCRIPT)
    cc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cc)
    return cc


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env=env)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="comment-check-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("base\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "remote", "add", "origin", "https://github.com/acme/widget.git")
        git(self.repo, "checkout", "-q", "-b", "feature")
        for name, body in FILES.items():
            p = self.repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(body))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "feature")
        self.fake = self.tmp / "fake-claude"
        self.fake.write_text(FAKE)
        self.fake.chmod(0o755)
        self.log = self.tmp / "claude.log"
        self.fake_gh = self.tmp / "fake-gh"
        self.fake_gh.write_text(FAKE_GH)
        self.fake_gh.chmod(0o755)
        self.gh_log = self.tmp / "gh.log"
        self.state = self.tmp / "state"
        self.env = dict(os.environ, COMMENT_CHECK_CLAUDE=str(self.fake), FAKE_CLAUDE_LOG=str(self.log),
                        COMMENT_CHECK_GH=str(self.fake_gh), FAKE_GH_LOG=str(self.gh_log),
                        COMMENT_CHECK_STATE=str(self.state))
        for name in ("HOOK_DISABLED", "FAKE_GH_MODE", "FAKE_GH_HEAD", "FAKE_GH_BASE"):
            self.env.pop(name, None)

    def tearDown(self):
        subprocess.run(["rm", "-rf", str(self.tmp)], check=False)

    def cli(self, *args, env=None, stdin=None):
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], check=False, capture_output=True, text=True,
                              env=env or self.env, input=stdin, cwd=self.repo, timeout=60)

    def payload(self, command="gh pr create --fill", stdout="https://github.com/acme/widget/pull/7\n", cwd=None):
        return json.dumps({"tool_name": "Bash", "tool_input": {"command": command},
                           "tool_response": {"stdout": stdout, "stderr": "", "interrupted": False},
                           "cwd": str(cwd or self.repo)})

    def pre_payload(self, command="git push -u origin feature", cwd=None, session="sess-one"):
        return json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": session,
                           "tool_input": {"command": command}, "cwd": str(cwd or self.repo)})

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []


class Registration(unittest.TestCase):
    def test_documented_opt_in_through_seed_and_merge(self):
        section = (ROOT / "README.md").read_text().split("## Optional first-push comment check\n", 1)[1]
        example = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / "custom config"
            cfg.mkdir()
            (cfg / "scripts").symlink_to(ROOT / "scripts")
            (cfg / "hooks").symlink_to(ROOT / "hooks")
            live, base, desired = (cfg / name for name in ("settings.json", "base.json", "desired.json"))
            overlay = home / "opt-in.json"
            overlay.write_text(json.dumps(example))
            target = cfg / "scripts/comment-check-hook.sh"
            expected = {"type": "command", "timeout": 180, "command": f'[ ! -x "{target}" ] || exec "{target}"'}

            def seed(output, *extra):
                subprocess.run(["node", ROOT / "lib/settings-seed.js", ROOT / "settings.json", output,
                                cfg, home, "", *extra], check=True, stdout=subprocess.PIPE)

            def registrations(file):
                return [hook for group in json.loads(file.read_text())["hooks"]["PreToolUse"]
                        if group.get("matcher") == "Bash" for hook in group["hooks"]
                        if "comment-check-hook.sh" in hook.get("command", "")]

            seed(live)
            self.assertEqual(registrations(live), [])
            shutil.copyfile(live, base)
            def apply_overlay():
                seed(desired, overlay)
                self.assertEqual(registrations(desired), [expected])
                subprocess.run(["node", ROOT / "lib/settings-apply.js", "--desired", desired, "--live", live,
                                "--base", base, "--config-dir", cfg, "--home", home], check=True,
                               stdout=subprocess.PIPE)
                self.assertEqual(registrations(live), [expected])

            apply_overlay()
            apply_overlay()

            # A host that already registered the same command need not replace its live entry.
            seed(base)
            before = json.loads(live.read_text())
            apply_overlay()
            self.assertEqual(json.loads(live.read_text()), before)

            # Removing the managed opt-in must leave every unrelated setting intact.
            seed(base, overlay)
            seed(desired)
            subprocess.run(["node", ROOT / "lib/settings-apply.js", "--desired", desired, "--live", live,
                            "--base", base, "--config-dir", cfg, "--home", home], check=True,
                           stdout=subprocess.PIPE)
            self.assertEqual(registrations(live), [])
            self.assertEqual(json.loads(live.read_text()), json.loads(desired.read_text()))


class Extract(Base):
    def test_real_git_line_bytes_keep_coordinates(self):
        git(self.repo, "checkout", "-q", "-b", "bytes", "main")
        cases = {"cr.py": b"s = 'a\rb'\n# ===== tail =====\n",
                 "crlf.py": b"s = 1\r\n# ===== tail =====\r\n",
                 "latin.py": b"s = '\xe9'\n# ===== tail =====\n"}
        for name, data in cases.items():
            (self.repo / name).write_bytes(data)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "byte fixtures")
        p = self.cli("--extract-only")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([(u["file"], u["line"], u["text"]) for u in json.loads(p.stdout)["units_list"]],
                         [(n, 2, "# ===== tail =====") for n in sorted(cases)])

    def test_real_git_paths_through_branch_and_hooks(self):
        git(self.repo, "checkout", "-q", "-b", "paths", "main")
        names = ["space name.py", "café.py", "tab\tname.py", 'quote"name.py', "slash\\name.py",
                 "trailing .py ", "tail.py\t", "single'quote.py"]
        for name in names:
            (self.repo / name).write_text("# ===== path =====\nx = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "path fixtures")
        supported = set(names) - {"trailing .py ", "tail.py\t"}
        cc = load_module()
        for quote in ("true", "false"):
            git(self.repo, "config", "core.quotePath", quote)
            with self.subTest(quote=quote, route="branch"):
                p = self.cli("--extract-only")
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual({u["file"] for u in json.loads(p.stdout)["units_list"]}, supported)
            with self.subTest(quote=quote, route="pre"):
                p = self.cli("--hook", stdin=self.pre_payload("git push -u origin paths"))
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertTrue(p.stdout, p.stderr)
                records = list((self.state / "stops").glob("*.json"))
                self.assertEqual({f["file"] for f in json.loads(records[0].read_text())["flagged"]}, supported)
            if self.state.exists():
                shutil.rmtree(self.state)
            with self.subTest(quote=quote, route="post"):
                p = self.cli("--hook", stdin=self.payload())
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(f"{len(supported)} of the {len(supported)}", p.stdout)
        # Git's unquoted header uses a tab terminator; it is not part of a space-containing path.
        diff = git(self.repo, "diff", *cc.PATCH, "main...HEAD").stdout
        self.assertIn("+++ b/space name.py\t\n", diff)
        with self.subTest(route="headers"):
            self.assertEqual({u["file"] for u in cc.units_from_diff(diff)}, supported)
        # Prospective commits include untracked paths through the no-index diff path too.
        (self.repo / "untracked café name.py").write_text("# ===== untracked =====\n")
        p = self.cli("--hook", stdin=self.pre_payload("git add -A && git commit -qm paths && git push"))
        self.assertEqual(p.returncode, 0, p.stderr)
        records = list((self.state / "stops").glob("*.json"))
        self.assertEqual({f["file"] for f in json.loads(records[0].read_text())["flagged"]},
                         supported | {"untracked café name.py"})

    def test_the_readers_git_config_does_not_change_what_is_found(self):
        # With diff.noprefix set, every path was unreadable and the check said the branch added no comments.
        lib = self.tmp / "lib"
        lib.mkdir()
        git(lib, "init", "-q", "-b", "main")
        (lib / "l.py").write_text("# in the submodule\n")
        git(lib, "add", "-A")
        git(lib, "commit", "-q", "-m", "lib")
        git(self.repo, "checkout", "-q", "-b", "config", "main")
        (self.repo / "old.py").write_text("".join(f"# note {i}\nv{i} = {i}\n" for i in range(9)))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "on main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        (self.repo / "sub").mkdir()
        git(self.repo, "mv", "old.py", "sub/moved.py")
        (self.repo / "sub" / "in.py").write_text("# inside\nx = 1\n")
        (self.repo / "out.ts").write_text("// outside\nlet a = 1;\n")
        git(self.repo, "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", str(lib), "vend")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "config fixtures")
        for setting in ("pull.rebase=true", "diff.noprefix=true", "diff.mnemonicPrefix=true",
                        "diff.dstPrefix=new/", "diff.relative=true", "diff.renames=false", "diff.submodule=diff",
                        "diff.external=true", "diff.colorMoved=zebra", "color.ui=always"):
            name, value = setting.split("=")
            git(self.repo, "config", name, value)
            for folder in (".", "sub"):
                with self.subTest(setting=setting, folder=folder):
                    p = self.cli("--extract-only", "-C", folder)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertEqual({(u["file"], u["line"]) for u in json.loads(p.stdout)["units_list"]},
                                     {("out.ts", 1), ("sub/in.py", 1)})
            git(self.repo, "config", "--unset", name)

    def test_units_skip_paths_and_filter(self):
        p = self.cli("--extract-only", "-C", ".", "--base", "origin/main")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)
        got = {(u["file"], u["line"], u["kind"]) for u in r["units_list"]}
        self.assertEqual(got, {
            ("app.py", 2, "block"), ("app.py", 4, "block"), ("app.py", 7, "trailing"),
            ("web.ts", 1, "block"), ("web.ts", 3, "block"), ("web.ts", 5, "block"), ("schema.sql", 1, "block")})
        # The three tool directives (noqa, eslint-disable, SPDX) are dropped; vendor/ and .d.ts are skipped.
        self.assertEqual((r["units"], r["tool_directives"], r["checked"]), (10, 3, 7))
        self.assertEqual(self.calls(), [], "extract-only must not call the model")
        unit = next(u for u in r["units_list"] if u["line"] == 4)
        self.assertIn("send()", unit["after"])
        self.assertIn("count = 0", unit["before"])

    def test_shebang_is_not_a_comment_and_coding_line_is_a_directive(self):
        cc = load_module()
        diff = textwrap.dedent("""\
            diff --git a/tool.py b/tool.py
            new file mode 100644
            --- /dev/null
            +++ b/tool.py
            @@ -0,0 +1,4 @@
            +#!/usr/bin/env python3
            +# -*- coding: utf-8 -*-
            +x = 1
            +# increment x
            """)
        units = cc.units_from_diff(diff)
        self.assertEqual([(u["line"], u["text"]) for u in units],
                         [(2, "# -*- coding: utf-8 -*-"), (4, "# increment x")])
        self.assertEqual([cc.tool_directive(u) for u in units], [True, False])

    def test_pointer_write_is_code_and_doc_continuation_is_a_comment(self):
        cc = load_module()
        diff = textwrap.dedent("""\
            diff --git a/gen.c b/gen.c
            new file mode 100644
            --- /dev/null
            +++ b/gen.c
            @@ -0,0 +1,6 @@
            +/* lookup table */
            +static void load(Item **out, int n) {
            +  *out=calloc(n + 1, sizeof(Item));
            +  *out = calloc(n + 1, sizeof(Item));
            +  **out = (Item){0};
            +}
            diff --git a/api.ts b/api.ts
            --- a/api.ts
            +++ b/api.ts
            @@ -1,3 +1,5 @@
             /**
            + * Retries once on a 429.
            + *
              * Sends the batch.
              */
            """)
        units = cc.units_from_diff(diff)
        self.assertEqual([(u["file"], u["line"], u["text"]) for u in units],
                         [("gen.c", 1, "/* lookup table */"), ("api.ts", 2, " * Retries once on a 429.\n *")])

    def test_a_line_is_numbered_as_git_numbers_it(self):
        # git counts lines by newline. A form feed or a lone carriage return above a comment is not a line break,
        # and a file with CRLF endings has one line per CRLF.
        cc = load_module()
        head = "diff --git a/f.py b/f.py\n--- a/f.py\n+++ b/f.py\n@@ -1,3 +1,4 @@\n"
        for above in (" a = 1\n \f\n b = 2\n", " a = 1\n s = 'x\ry'\n b = 2\n", " a = 1\r\n c = 3\r\n b = 2\r\n"):
            units = cc.units_from_diff(head + above + "+# why the retry is safe\n")
            self.assertEqual([(u["line"], u["text"]) for u in units], [(4, "# why the retry is safe")], repr(above))
        units = cc.units_from_diff(head + " a = 1\r\n c = 3\r\n b = 2\r\n+# why the retry is safe\r\n")
        self.assertEqual([(u["line"], u["text"]) for u in units], [(4, "# why the retry is safe")])
        # git's "\ No newline at end of file" marker is not a line of the file.
        nonl = ("diff --git a/f.py b/f.py\n--- a/f.py\n+++ b/f.py\n@@ -1,2 +1,4 @@\n a = 1\n-b = 2\n"
                "\\ No newline at end of file\n+b = 2\n+c = 3\n+# why the retry is safe\n")
        self.assertEqual([(u["line"], u["text"]) for u in cc.units_from_diff(nonl)], [(4, "# why the retry is safe")])

    def test_directive_filter_spares_prose(self):
        cc = load_module()
        directive = ["# noqa: E501", "# type: ignore[attr-defined]", "// @ts-expect-error untyped lib",
                     "# shellcheck disable=SC2086", "/* eslint-disable */", "// biome-ignore lint: x",
                     "//go:build linux", "# pragma: no cover", "# Copyright 2026 Example"]
        prose = ["# a pragmatic fallback for slow disks", "// eslint cannot see through this proxy",
                 "# the global lock is held here", "// generated ids are never reused"]
        for t in directive:
            self.assertTrue(cc.tool_directive({"kind": "block", "text": t, "file": "x.py"}), t)
        for t in prose:
            self.assertFalse(cc.tool_directive({"kind": "block", "text": t, "file": "x.py"}), t)
        trailing = {"kind": "trailing", "text": "import os  # noqa: F401", "file": "x.py"}
        self.assertTrue(cc.tool_directive(trailing))
        self.assertEqual(cc.comment_part(trailing), "# noqa: F401")

    def test_a_shell_heredoc_body_is_not_a_comment(self):
        # Issue #1000: a Markdown heading or a rule line a script writes through a heredoc read as a comment.
        cc = load_module()
        diff = textwrap.dedent("""\
            diff --git a/t.sh b/t.sh
            new file mode 100644
            --- /dev/null
            +++ b/t.sh
            @@ -0,0 +1,20 @@
            +cat > out.md <<'MD'
            +# Title
            +
            +# ----------
            +MD
            +# why the fixture has two headings
            +x=1 # one-based
            +	cat <<-EOF
            +	# indented body
            +	EOF
            +grep -c '#' <<< "# a here-string is one line"
            +# after the here-string
            +n=$((1 << 3)) # a shift opens no heredoc
            +# after the shift
            +cat <<A <<"B"
            +# body of A
            +A
            +# body of B
            +B
            +# after both
            +echo "a << b" > out.txt
            +# after a quoted <<
            +cat > bin/gh <<'STUB'
            +#!/usr/bin/env bash
            +# a stub script's own comment is read
            +STUB
            """)
        units = cc.units_from_diff(diff)
        self.assertEqual([(u["line"], u["text"]) for u in units], [
            (6, "# why the fixture has two headings"), (7, "x=1 # one-based"), (12, "# after the here-string"),
            (13, "n=$((1 << 3)) # a shift opens no heredoc"), (14, "# after the shift"), (20, "# after both"),
            (22, "# after a quoted <<"), (25, "# a stub script's own comment is read")])

    def test_a_heredoc_is_followed_through_unchanged_lines_and_only_in_shell(self):
        cc = load_module()
        shell = textwrap.dedent("""\
            diff --git a/gen.sh b/gen.sh
            --- a/gen.sh
            +++ b/gen.sh
            @@ -1,4 +1,6 @@
             cat > page.md <<'MD'
             # Weekly check
            +## good: only a tone word here
            +# =====
             MD
            +# the page has one heading per tone
             echo done
            """)
        self.assertEqual([(u["line"], u["text"]) for u in cc.units_from_diff(shell)],
                         [(6, "# the page has one heading per tone")])
        python = shell.replace("gen.sh", "gen.py")
        self.assertEqual([u["line"] for u in cc.units_from_diff(python)], [3, 6])

    def test_comment_marker_inside_a_string_is_code(self):
        cc = load_module()
        inside = {"hash": ['    check("- a.py:2 restates the code: # increment x", reason)', "say 'use # for ids' now"],
                  "c": ['    printf("a // b");', "  url = 'see // here';"]}
        for lang, lines in inside.items():
            for line in lines:
                self.assertIsNone(cc.trailing_comment(line, lang), line)
        self.assertEqual(cc.trailing_comment("x = 1  # one-based", "hash"), "# one-based")
        self.assertEqual(cc.trailing_comment("n++;  // skip the header", "c"), "// skip the header")

    def test_added_triple_plus_inside_hunk_stays_in_current_file(self):
        cc = load_module()
        diff = textwrap.dedent("""\
            diff --git a/real.py b/real.py
            --- a/real.py
            +++ b/real.py
            @@ -1,2 +1,6 @@
             x = 1
            +doc = '''
            +++ b/fake.py
            +'''
            +# belongs to real.py
             y = 2
            diff --git a/deleted.py b/deleted.py
            deleted file mode 100644
            --- a/deleted.py
            +++ /dev/null
            @@ -1,2 +0,0 @@
            -# old line 1
            -# old line 2
            diff --git a/app.ts b/app.ts
            --- a/app.ts
            +++ b/app.ts
            @@ -1 +1,2 @@
            -counter;
            +++ counter;
            +// belongs to app.ts
            diff --git a/one.py b/one.py
            --- a/one.py
            +++ b/one.py
            @@ -1 +1 @@
            -old = 1
            +++ b/fake2.py
            +++ b/next.py
            @@ -0,0 +1 @@
            +# belongs to next.py
            """)
        units = cc.units_from_diff(diff)
        self.assertEqual([(u["file"], u["line"], u["text"]) for u in units], [
            ("real.py", 5, "# belongs to real.py"),
            ("app.ts", 2, "// belongs to app.ts"),
            ("next.py", 1, "# belongs to next.py"),
        ])

    def test_real_git_diff_with_added_triple_plus_line(self):
        git(self.repo, "checkout", "-q", "-b", "triple-plus", "main")
        (self.repo / "fixture.py").write_text('DIFF = """\n++ b/fake.py\n"""\n# real fixture comment\n')
        (self.repo / "second.py").write_text("# second file comment\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "triple plus fixture")
        p = self.cli("--extract-only")
        self.assertEqual(p.returncode, 0, p.stderr)
        units = json.loads(p.stdout)["units_list"]
        self.assertEqual([(u["file"], u["line"], u["text"]) for u in units], [
            ("fixture.py", 4, "# real fixture comment"),
            ("second.py", 1, "# second file comment"),
        ])

    def test_trailing_comment_linear_on_adversarial_long_lines_and_exact_on_edges(self):
        cc = load_module()
        # Exact edge-case parity with the original trailing-comment rules.
        self.assertEqual(cc.trailing_comment("x = 1 #nospace", "hash"), "#nospace")
        self.assertIsNone(cc.trailing_comment("x = 1 #  two spaces", "hash"))
        self.assertIsNone(cc.trailing_comment("   # full comment line", "hash"))
        self.assertIsNone(cc.trailing_comment("x = 'a'  # after quote", "hash"))
        self.assertEqual(cc.trailing_comment("n++; //nospace", "c"), "//nospace")
        self.assertIsNone(cc.trailing_comment("n++; //  two spaces", "c"))
        self.assertIsNone(cc.trailing_comment("n++; // ://url", "c"))
        self.assertEqual(cc.trailing_comment("n++; //   skip // keep", "c"), "// keep")
        self.assertIsNone(cc.trailing_comment("const s = `a`  // after backtick", "c"))
        self.assertEqual(cc.trailing_comment("x = 1  // trailing nl\n", "c"), "// trailing nl")
        self.assertIsNone(cc.trailing_comment("x = 1  // a\nb", "c"))
        # Adversarial 60k-char lines that triggered O(N^2) regex backtracking must finish in milliseconds.
        cases = [
            ("a" * 60000, "c", None),
            ("a" * 60000 + " //   ", "c", None),
            ("a //  " * 10000, "c", None),
            ("a" * 60000 + " // end", "c", "// end"),
            ("a" * 60000, "hash", None),
            ("a" * 60000 + " #   ", "hash", None),
            ("a " * 30000 + " #   ", "hash", None),
            ("a" * 60000 + " # end", "hash", "# end"),
        ]
        started = time.monotonic()
        for line, lang, want in cases:
            self.assertEqual(cc.trailing_comment(line, lang), want, (lang, len(line), want))
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0, f"trailing_comment took {elapsed:.2f}s on 60k adversarial lines (expected linear)")


class Label(Base):
    def test_flags_follow_the_clutter_rule(self):
        p = self.cli("--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)
        got = {(f["file"], f["line"], f["kind"]) for f in r["flags"]}
        # Only T, S and X are flagged. The history comment (H), both TODOs (E, with and without a
        # ticket) and the reason (D) are labelled but not flagged.
        self.assertEqual(got, {("app.py", 2, "T"), ("web.ts", 1, "S"), ("schema.sql", 1, "T")})
        self.assertEqual(r["model"], "fake-model")

    def test_isolation_flags_and_env(self):
        self.cli("--json")
        (call,) = self.calls()
        a = call["args"]
        self.assertEqual(call["mds"], "1")
        self.assertEqual(a[a.index("--model") + 1], "haiku")
        self.assertEqual(a[a.index("--tools") + 1], "")
        self.assertEqual(a[a.index("--setting-sources") + 1], "")
        for flag in ("-p", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, a)
        self.assertEqual(json.loads(a[a.index("--settings") + 1]), {"disableAllHooks": True})
        schema = json.loads(a[a.index("--json-schema") + 1])
        self.assertEqual(schema["properties"]["labels"]["minItems"], 7)

    def test_missing_ids_are_unlabelled_not_flagged(self):
        env = dict(self.env, FAKE_CLAUDE_MODE="drop")
        r = json.loads(self.cli("--json", env=env).stdout)
        self.assertEqual(r["unlabelled"], 1)
        self.assertEqual(len(r["flags"]), 3)

    def test_labeller_failure_exits_3(self):
        env = dict(self.env, FAKE_CLAUDE_MODE="fail")
        p = self.cli(env=env)
        self.assertEqual(p.returncode, 3)
        self.assertIn("labeller exited 1", p.stderr)
        self.assertIn("nothing was checked", p.stderr)
        self.assertNotIn("no clutter flagged", p.stdout)

    def test_chunks_of_40_cover_every_unit(self):
        units = [{"id": f"U{i:03d}", "file": "a.py", "kind": "block", "text": f"# increment {i}", "before": "",
                  "after": "i += 1"} for i in range(85)]
        f = self.tmp / "units.json"
        f.write_text(json.dumps(units))
        p = self.cli("--label", str(f))
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual((len(r["labels"]), r["chunks"]), (85, 3))
        sizes = [json.loads(c["args"][c["args"].index("--json-schema") + 1])["properties"]["labels"]["minItems"]
                 for c in self.calls()]
        self.assertEqual(sorted(sizes), [5, 40, 40])


class Hook(Base):
    def hook(self, payload, env=None):
        p = self.cli("--hook", env=env, stdin=payload)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_pr_create_success_returns_context(self):
        out = json.loads(self.hook(self.payload()))
        ctx = out["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "PostToolUse")
        self.assertIn("3 of the 7 comments", ctx["additionalContext"])
        self.assertIn("- web.ts:1 banner or separator: // ===== helpers =====", ctx["additionalContext"])
        self.assertNotIn("TODO", ctx["additionalContext"])
        self.assertIn("nothing was changed", ctx["additionalContext"])

    def test_pr_head_and_base_come_from_gh(self):
        self.hook(self.payload())
        self.assertEqual([json.loads(x) for x in self.gh_log.read_text().splitlines()],
                         [["pr", "view", "https://github.com/acme/widget/pull/7", "--json", "headRefOid,baseRefName"]])
        # A base at the head adds nothing, so the PR's base, not origin/HEAD, is what was diffed.
        git(self.repo, "update-ref", "refs/remotes/origin/release", "HEAD")
        self.assertEqual(self.hook(self.payload(), env=dict(self.env, FAKE_GH_BASE="release")), "")
        self.assertEqual(len(self.calls()), 1)

    def test_other_checkout_of_the_repo_reads_the_pr_head(self):
        # The payload's cwd is the session's folder, which a `cd` out of it does not change.
        feature = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        other = self.tmp / "other"
        git(self.repo, "worktree", "add", "-q", "-b", "other", str(other), "main")
        (other / "o.py").write_text("x = 1\n# increment x in the other checkout\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "other")
        out = self.hook(self.payload(cwd=other), env=dict(self.env, FAKE_GH_HEAD=feature))
        ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("3 of the 7", ctx)
        self.assertNotIn("other checkout", ctx)

    def test_silent_paths(self):
        cases = {
            "other command": self.payload(command="git push -u origin feature"),
            "create failed": self.payload(stdout="pull request create failed: GraphQL error\n"),
            "other repo": self.payload(stdout="https://github.com/other/thing/pull/7\n"),
            "not json": "{",
            "other tool": json.dumps({"tool_name": "Read", "tool_input": {}}),
        }
        for name, payload in cases.items():
            self.assertEqual(self.hook(payload), "", name)
        self.assertFalse(self.gh_log.exists(), "these paths end before asking gh")
        gh_cases = {"gh fails": {"FAKE_GH_MODE": "fail"}, "gh answers junk": {"FAKE_GH_MODE": "junk"},
                    "head not here": {"FAKE_GH_HEAD": "0" * 40}, "base not here": {"FAKE_GH_BASE": "nowhere"}}
        for name, extra in gh_cases.items():
            self.assertEqual(self.hook(self.payload(), env=dict(self.env, **extra)), "", name)
        self.assertEqual(self.calls(), [], "no silent path may call the model")

    def test_disabled_failing_and_hanging_labeller_are_silent(self):
        self.assertEqual(self.hook(self.payload(), env=dict(self.env, HOOK_DISABLED="x,post:bash:comment-check")), "")
        self.assertEqual(self.hook(self.payload(), env=dict(self.env, FAKE_CLAUDE_MODE="fail")), "")
        env = dict(self.env, FAKE_CLAUDE_MODE="hang", COMMENT_CHECK_CALL_TIMEOUT="2")
        self.assertEqual(self.hook(self.payload(), env=env), "")

    def test_no_comments_is_silent(self):
        git(self.repo, "checkout", "-q", "-b", "plain", "main")
        (self.repo / "b.py").write_text("x = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "plain")
        self.assertEqual(self.hook(self.payload()), "")
        self.assertEqual(self.calls(), [])


class PrePush(Base):
    def saved_hold(self, files, flags):
        """A historical synthetic hold, with committed source and real pushed refs; no model call."""
        git(self.repo, "checkout", "-q", "-b", "scoring", "main")
        for name, text in files.items():
            (self.repo / name).write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "held source")
        return {"common": str(self.repo / ".git"), "branch": "scoring",
                "head": git(self.repo, "rev-parse", "HEAD").stdout.strip(),
                "base": git(self.repo, "rev-parse", "main").stdout.strip(), "flagged": flags}

    def score_record(self, rec):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "pushed source")
        git(self.repo, "update-ref", "refs/remotes/origin/scoring", "HEAD")
        return load_module().outcome(rec)

    def test_module_split_follows_a_block_without_a_rename(self):
        block = "def parse():\n    # ----------\n    x = 1\n    return x\n"
        rest = "".join(f"v{i} = {i}\n" for i in range(40))
        rec = self.saved_hold({"module.py": rest + block},
                              [{"file": "module.py", "line": 42, "comment": "# ----------"}])
        (self.repo / "module.py").write_text(rest)
        (self.repo / "parser.py").write_text(block)
        self.assertEqual(self.score_record(rec)[:2], (0, 1))
        self.assertNotIn("R", git(self.repo, "diff", "--name-status", "-M", rec["head"], "HEAD").stdout)

    def test_top_level_banner_follows_its_definition_to_a_new_file_start(self):
        rest = "".join(f"v{i} = {i}\n" for i in range(40))
        block = "# ===== Parsing =====\ndef parse():\n    return 1\n"
        rec = self.saved_hold({"module.py": rest + block},
                              [{"file": "module.py", "line": 41, "comment": "# ===== Parsing ====="}])
        (self.repo / "module.py").write_text(rest)
        (self.repo / "parser.py").write_text(block)
        self.assertEqual(self.score_record(rec)[:2], (0, 1))
        self.assertNotIn("R", git(self.repo, "diff", "--name-status", "-M", rec["head"], "HEAD").stdout)

    def test_unchanged_banner_between_edited_code_lines_is_carried(self):
        rec = self.saved_hold({"module.py": "a = 1\n# ----------\nb = 2\n"},
                              [{"file": "module.py", "line": 2, "comment": "# ----------"}])
        (self.repo / "module.py").write_text("a = 10\n# ----------\nb = 20\n")
        self.assertEqual(self.score_record(rec)[:2], (0, 1))

    def test_rewrite_is_not_hidden_by_an_unrelated_new_copy(self):
        source = "def parse():\n    # ----------\n    return 1\n\ndef other():\n    return 2\n"
        rec = self.saved_hold({"module.py": source},
                              [{"file": "module.py", "line": 2, "comment": "# ----------"}])
        (self.repo / "module.py").write_text(source.replace("# ----------", "# ==========")
                                            + "\ndef added():\n    # ----------\n    return 3\n")
        self.assertEqual(self.score_record(rec)[:2], (1, 1))

    def test_multiline_truncated_and_trailing_blocks_follow_code_moves(self):
        cc = load_module()
        long = "# =====\n# " + "detail " * 250 + "\n# ====="
        block = "def parse():\n    " + long.replace("\n", "\n    ") + "\n    return 1\n"
        trailing = "def count():\n    x = 1  # increment x\n    return x\n"
        rec = self.saved_hold({"module.py": block + "\n" + trailing}, [
            {"file": "module.py", "line": 2, "comment": ("    " + long.replace("\n", "\n    "))[:cc.UNIT_CHARS]},
            {"file": "module.py", "line": 8, "comment": "# increment x"}])
        (self.repo / "module.py").write_text(trailing)
        (self.repo / "parser.py").write_text(block)
        self.assertEqual(self.score_record(rec)[:2], (0, 2))
        # Rewriting the original's saved prefix still counts, even with a new exact copy elsewhere.
        (self.repo / "parser.py").write_text(block.replace("# =====", "# -----", 1)
                                            + "\ndef unrelated():\n    "
                                            + long.replace("\n", "\n    ") + "\n    return 9\n")
        self.assertEqual(self.score_record(rec)[:2], (1, 2))

    def test_shifted_and_unflagged_copies_keep_their_correspondence(self):
        source = ("def old():\n    # ----------\n    return 0\n\ndef flagged():\n    # ----------\n"
                  "    return 1\n\ndef second():\n    # ----------\n    return 2\n")
        flags = [{"file": "module.py", "line": n, "comment": "# ----------"} for n in (6, 10)]
        rec = self.saved_hold({"module.py": source}, flags)
        # Removing an unflagged duplicate and shifting both flags must not credit a cleanup of the flags.
        shifted = "prefix = 0\n" + source.replace("    # ----------\n", "", 1)
        (self.repo / "module.py").write_text(shifted)
        self.assertEqual(self.score_record(rec)[:2], (0, 2))
        (self.repo / "module.py").write_text(shifted.replace("# ----------", "# ==========", 1)
                                            + "\ndef added():\n    # ----------\n    return 3\n")
        self.assertEqual(self.score_record(rec)[:2], (1, 2))

    def test_identical_flags_in_two_files_cannot_claim_one_survivor_twice(self):
        source = "def parse():\n    # ----------\n    return 1\n"
        rec = self.saved_hold({"one.py": source, "two.py": source},
                              [{"file": name, "line": 2, "comment": "# ----------"}
                               for name in ("one.py", "two.py")])
        (self.repo / "two.py").unlink()
        (self.repo / "one.py").write_text("prefix = 0\n" + source)
        self.assertEqual(self.score_record(rec)[:2], (1, 2))

    def test_trailing_comment_uses_the_code_on_its_own_line(self):
        source = "start = 0\na = 1  # increment\nend = 0\n\nstart = 0\nb = 2  # increment\nend = 0\n"
        rec = self.saved_hold({"one.py": source},
                              [{"file": "one.py", "line": 2, "comment": "# increment"}])
        (self.repo / "one.py").write_text(source.replace("a = 1  # increment", "a = 1  # rewritten"))
        self.assertEqual(self.score_record(rec)[:2], (1, 1))

    def test_inserting_code_beside_an_unchanged_flag_does_not_credit_a_rewrite(self):
        source = "def parse():\n    # ----------\n    return 1\n"
        rec = self.saved_hold({"module.py": source},
                              [{"file": "module.py", "line": 2, "comment": "# ----------"}])
        (self.repo / "module.py").write_text("prefix = 0\n" + source.replace("    return", "    x = 0\n    return"))
        self.assertEqual(self.score_record(rec)[:2], (0, 1))

    def test_renames_use_literal_machine_paths(self):
        cc = load_module()
        rec = self.saved_hold({"old.py": "# =====\n" + "x = 1\n" * 20},
                              [{"file": "old.py", "line": 1, "comment": "# ====="}])
        common = rec["common"]
        for name in ["café.py", "space name.py", "tab\tname.py", 'quote"name.py', "slash\\name.py"]:
            with self.subTest(name=name):
                git(self.repo, "mv", "old.py", name)
                git(self.repo, "commit", "-q", "-m", "rename")
                try:
                    self.assertEqual(cc._moved_to(common, rec["head"], rec["base"], "HEAD", "old.py"), name)
                finally:
                    git(self.repo, "mv", name, "old.py")
                    git(self.repo, "commit", "-q", "-m", "restore name")

    def test_scoring_uses_lf_inside_comment_text(self):
        cc = load_module()
        rec = self.saved_hold({"odd.py": "placeholder\n"}, [])
        for odd in ("\f", "\r", "\u2028", "\u0085"):
            with self.subTest(odd=repr(odd)):
                original = f"# left{odd}# right\nx = 1\n"
                (self.repo / "odd.py").write_bytes(original.encode())
                git(self.repo, "add", "-A")
                git(self.repo, "commit", "-q", "-m", "odd held line")
                rec["head"] = git(self.repo, "rev-parse", "HEAD").stdout.strip()
                units = cc.branch_units(str(self.repo), "main")
                self.assertEqual([(u["line"], u["text"]) for u in units], [(1, original.split("\n")[0])])
                rec["flagged"] = [{"file": "odd.py", "line": 1, "comment": units[0]["text"]}]
                self.assertEqual(self.score_record(rec)[:2], (0, 1))
                # Same fragments on separate Git lines are a rewrite, not the original one-line comment.
                (self.repo / "odd.py").write_bytes(b"# left\n# right\nx = 1\n")
                self.assertEqual(self.score_record(rec)[:2], (1, 1))

    def test_malformed_holds_do_not_abort_or_sanitize_history(self):
        self.held(self.pre())
        git(self.repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        original = self.stops()[0]
        bad_flags = [[{"line": 1, "comment": "# ====="}],
                     [{"file": "web.ts", "comment": "// ===== helpers ====="}],
                     [{"file": "web.ts", "line": "no", "comment": "// ===== helpers ====="}],
                     [None], "not a list", [{"file": [], "line": 1, "comment": "# ====="}],
                     [{"file": "web.ts", "line": -1, "comment": "# ====="}],
                     [{"file": "web.ts", "line": 1, "comment": []}]]
        paths = []
        for i, flags in enumerate(bad_flags):
            path = self.state / "stops" / f"malformed-{i}.json"
            path.write_text(json.dumps(dict(original, flagged=flags)))
            paths.append((path, path.read_bytes()))
        for i, record in enumerate(([], None, dict(original, outcome={"changed": "bad"}),
                                    dict(original, session=[], rule=[]), dict(original, common="bad\0path"))):
            path = self.state / "stops" / f"bad-record-{i}.json"
            path.write_text(json.dumps(record))
            paths.append((path, path.read_bytes()))
        for path, before in paths:
            # Exercise each malformed shape independently, so one early failure cannot hide another.
            for other, _ in paths:
                if other.exists():
                    other.unlink()
            path.write_bytes(before)
            with self.subTest(record=path.name):
                p = self.cli("--stops")
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn("0 of 1 flagged comments changed", p.stdout)
                self.assertEqual(path.read_bytes(), before, path.name)

    def test_absent_path_never_reads_the_root_tree_as_a_file(self):
        rec = self.saved_hold({"gone.py": "# ----------\nx = 1\n", "# ----------": "data\n"},
                              [{"file": "gone.py", "line": 1, "comment": "# ----------"}])
        (self.repo / "gone.py").unlink()
        self.assertEqual(self.score_record(rec)[:2], (1, 1))
        cc = load_module()
        self.assertIsNone(cc._show(rec["common"], "HEAD", ""))
        self.assertIsNone(cc._show(rec["common"], "HEAD", "missing.py"))
        self.assertEqual(cc._carried(rec["common"], rec["head"], rec["base"], "HEAD",
                                     "gone.py", cc._rows("# ----------"), False, [1]), 0)

    def pre(self, command="git push -u origin feature", cwd=None, env=None):
        p = self.cli("--hook", env=env, stdin=self.pre_payload(command, cwd))
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def held(self, out, msg=None):
        self.assertTrue(out, msg)
        d = json.loads(out)["hookSpecificOutput"]
        self.assertEqual((d["hookEventName"], d["permissionDecision"]), ("PreToolUse", "deny"), msg)
        return d["permissionDecisionReason"]

    def stops(self):
        d = self.state / "stops"
        return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []

    def checks(self):
        p = self.state / "checks.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_first_push_is_held_once_then_goes_through(self):
        reason = self.held(self.pre())
        self.assertTrue(reason.startswith("comment-check held this branch's first push once; the same push run "
                                          "again goes through. End this turn with the branch pushed."))
        self.assertIn("commit, then run the same push", reason)
        self.assertIn("not yours to tidy, run the same push unchanged", reason)
        self.assertIn("1 of the 7 comments this branch adds read as a banner or separator line", reason)
        self.assertIn("- web.ts:1 banner or separator: // ===== helpers =====", reason)
        self.assertIn("keep its words as a plain comment when they state a rule", reason)
        self.assertIn("Leave every other comment as it is", reason)
        self.assertIn("separate from the push gate", reason)
        for unshown in ("increment the counter", "increment the version", "restates the code"):
            self.assertNotIn(unshown, reason, "a flag the hold does not act on is not shown")
        [stop] = self.stops()
        self.assertEqual((stop["session"], stop["branch"], stop["rule"]), ("sess-one", "feature", "ruled-banner"))
        self.assertEqual((stop["flags"], stop["held"], stop["kinds"]), (3, 1, {"T": 2, "S": 1, "X": 0}))
        self.assertEqual([(f["file"], f["kind"]) for f in stop["flagged"]], [("web.ts", "S")])
        self.assertNotIn("repush", stop)
        self.assertIn("holds, ruled-banner rule (since #977 was judged): 1 from 1 sessions; 1 with no push recorded "
                      "since the hold;", self.cli("--stops").stdout)
        # The session pushes again with an edit in the same command: the push goes through, unchecked, and the
        # outcome is read from the pushed branch, not from the working tree the hook saw before the edit ran.
        self.assertEqual(self.pre("sed -i '/===== helpers/d' web.ts && git commit -qam tidy && git push"), "")
        self.assertEqual(len(self.calls()), 1, "the re-push is not checked again")
        [stop] = self.stops()
        self.assertIn("ts", stop["repush"])
        self.assertIn("feature: re-pushed; no pushed copy of the branch here", self.cli("--stops").stdout)
        # A comment the hold did not ask about is not scored, whatever the session does with it.
        app = self.repo / "app.py"
        app.write_text(app.read_text().replace("# increment the counter\n", ""))
        git(self.repo, "commit", "-q", "-am", "drop a restatement")
        git(self.repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        self.assertIn("feature: re-pushed; 0 of 1 flagged comments changed (remote-tracking ref, read ",
                      self.cli("--stops").stdout)
        web = self.repo / "web.ts"
        web.write_text(web.read_text().replace("// ===== helpers =====\n", ""))
        git(self.repo, "commit", "-q", "-am", "tidy")
        git(self.repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        [rec] = self.checks()
        self.assertEqual((rec["session"], rec["flags"], rec["checked"]), ("sess-one", 3, 7))
        self.assertEqual((rec["rule"], rec["held"], rec["kinds"]), ("ruled-banner", 1, {"T": 2, "S": 1, "X": 0}))
        self.assertIsInstance(rec["seconds"], float)
        report = self.cli("--stops").stdout
        self.assertIn("holds, ruled-banner rule (since #977 was judged): 1 from 1 sessions; 0 with no push recorded "
                      "since the hold; 1 with at least one flagged comment changed in the pushed branch", report)
        self.assertNotIn("earlier rule", report, "with no hold from before the banner rule, that section is left out")
        self.assertNotIn("holds, banner rule", report, "with no hold under #977's rule, its section is left out")
        self.assertIn("feature: re-pushed; 1 of 1 flagged comments changed (remote-tracking ref, read ", report)
        self.assertIn("checks: 1, median", report)
        self.assertIn(f"checks under the ruled-banner rule: 1, median {rec['seconds']:.1f} s, max "
                      f"{rec['seconds']:.1f} s; flagged: restates the code 2, banner or separator 1, commented-out "
                      "code 0", report)
        git(self.repo, "update-ref", "refs/remotes/pr-merged/feature", "HEAD~2")
        self.assertIn("0 of 1 flagged comments changed (merged tip, read ", self.cli("--stops").stdout)
        # wt-sweep prunes the anchor and the branch: the outcome read last is kept in the hold's record.
        git(self.repo, "update-ref", "-d", "refs/remotes/pr-merged/feature")
        git(self.repo, "update-ref", "-d", "refs/remotes/origin/feature")
        self.assertIn("0 of 1 flagged comments changed (merged tip, read ", self.cli("--stops").stdout)

    def test_a_branch_with_no_banner_is_not_held(self):
        # Issue #977: a "restates the code" or commented-out-code flag no longer holds a push or reaches the session.
        quiet = "x = 1\n# increment x\ny = 2  # increment y\n# z = old_call(x)\nw = 3\n"
        git(self.repo, "checkout", "-q", "-b", "quiet", "main")
        (self.repo / "q.py").write_text(quiet)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "quiet")
        self.assertEqual(self.pre("git push -u origin quiet"), "")
        self.assertEqual(len(self.calls()), 1, "the branch was labelled")
        self.assertEqual(self.stops(), [], "no hold is recorded, so --stops counts none")
        [rec] = self.checks()
        self.assertEqual((rec["branch"], rec["flags"], rec["held"]), ("quiet", 3, 0))
        self.assertEqual((rec["rule"], rec["kinds"]), ("ruled-banner", {"T": 2, "S": 0, "X": 1}))
        report = self.cli("--stops").stdout
        self.assertIn("holds, ruled-banner rule (since #977 was judged): 0 from 0 sessions;", report)
        self.assertIn("flagged: restates the code 2, banner or separator 0, commented-out code 1", report)
        # Not held leaves no hold record: a first push that failed is labelled again when it is retried, and a
        # banner added in between is held then, once, with the other flags still unshown.
        self.assertEqual(self.pre("git push -u origin quiet"), "")
        self.assertEqual(len(self.calls()), 2, "the retried first push is labelled again")
        self.assertEqual(self.stops(), [])
        (self.repo / "q.py").write_text(quiet + "# ===== tail =====\n")
        git(self.repo, "commit", "-q", "-am", "banner")
        reason = self.held(self.pre("git push -u origin quiet"))
        self.assertIn("1 of the 4 comments", reason)
        self.assertIn("- q.py:6 banner or separator: # ===== tail =====", reason)
        self.assertNotIn("increment", reason)
        self.assertNotIn("old_call", reason)
        [stop] = self.stops()
        self.assertEqual((stop["flags"], stop["held"], stop["kinds"]), (4, 1, {"T": 2, "S": 1, "X": 1}))
        self.assertEqual(self.pre("git push -u origin quiet"), "")
        self.assertEqual(len(self.calls()), 3, "held once: the push after the hold is not labelled")
        self.assertEqual([r["held"] for r in self.checks()], [0, 0, 1])

    def test_a_banner_with_no_rule_characters_is_counted_not_held(self):
        # The hold asks a session to take out rule characters. A comment the labeller calls a banner that has
        # none, such as a numbered section comment, is counted and not shown (#977, hold 4).
        git(self.repo, "checkout", "-q", "-b", "numbered", "main")
        (self.repo / "n.js").write_text("// SECTION 1. Parse the flags.\nconst a = 1;\n")
        (self.repo / "q.sql").write_text("-- SECTION plain words\nSELECT 1;\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "numbered")
        self.assertEqual(self.pre("git push -u origin numbered"), "")
        self.assertEqual(self.stops(), [])
        [rec] = self.checks()
        self.assertEqual((rec["flags"], rec["held"], rec["kinds"]), (2, 0, {"T": 0, "S": 2, "X": 0}))
        (self.repo / "q.sql").write_text("-- SECTION plain words\nSELECT 1;\n-- ----- SECTION ruled\nSELECT 2;\n")
        git(self.repo, "commit", "-q", "-am", "a ruled one")
        reason = self.held(self.pre("git push -u origin numbered"))
        self.assertIn("1 of the 3 comments this branch adds read as a banner or separator line", reason)
        self.assertIn(" and carry rule characters. For each line below", reason)
        self.assertIn("- q.sql:3 banner or separator: -- ----- SECTION ruled", reason)
        self.assertNotIn("Parse the flags", reason)
        self.assertNotIn("plain words", reason)
        [stop] = self.stops()
        self.assertEqual((stop["held"], stop["kinds"]["S"]), (1, 3))
        self.assertEqual([f["line"] for f in stop["flagged"]], [3], "only the held flag is scored later")

    def test_rule_characters(self):
        cc = load_module()
        ruled = ["# ===== helpers =====", "// ------------------------------------------------------------ name",
                 "    # -- inputs and their limits", "# name --", "#####", "/*****/", "/* ---- */",
                 " * ======", "-- ----- x", "--------", "# ─── box ───", "# x\n# ----------", "//////////"]
        plain = ["// 1. Parse the flags.", "-- plain words", "/**", "/** A doc comment. */", "#",
                 "## Section", "# a -- b, then c", "# name — what it does", "# --dry-run prints the plan",
                 "# --out-dir   where the files go", "# x = y == z", "/// A doc line.", "///", ""]
        self.assertEqual([c for c in ruled if not cc.has_rule(c)], [])
        self.assertEqual([c for c in plain if cc.has_rule(c)], [])

    def test_a_file_in_another_encoding_is_checked(self):
        # A byte that is not valid UTF-8 in the pushed diff once raised in the hook, which then let the push
        # through with no check and no record.
        git(self.repo, "checkout", "-q", "-b", "latin", "main")
        (self.repo / "l.py").write_bytes(b"# caf\xe9\nx = 1\n# ===== tail =====\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "latin")
        reason = self.held(self.pre("git push -u origin latin"))
        self.assertIn("- l.py:3 banner or separator: # ===== tail =====", reason)

    def test_the_base_is_the_remote_default_branch_the_branch_left(self):
        # Hold 2 in #977: a branch cut from upstream's main was diffed against origin's main, months behind, and
        # took in every comment the fork had not pulled.
        git(self.repo, "checkout", "-q", "main")
        (self.repo / "up.py").write_text("# ===== theirs =====\nu = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "upstream work origin has not pulled")
        git(self.repo, "remote", "add", "upstream", "https://github.com/acme/widget-upstream.git")
        git(self.repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "fork-work")
        (self.repo / "mine.py").write_text("# ===== mine =====\nm = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "mine")
        cc = load_module()
        self.assertEqual(cc.resolve_base(str(self.repo), None), "upstream/main")
        reason = self.held(self.pre("git push -u origin fork-work"))
        self.assertIn("1 of the 1 comments", reason)
        self.assertIn("- mine.py:1 banner or separator: # ===== mine =====", reason)
        self.assertNotIn("theirs", reason)
        [stop] = self.stops()
        self.assertEqual(stop["base"], git(self.repo, "rev-parse", "upstream/main").stdout.strip())
        # A tie goes to origin; a named base is used as named, or not at all.
        git(self.repo, "update-ref", "refs/remotes/origin/main", "upstream/main")
        self.assertEqual(cc.resolve_base(str(self.repo), None), "origin/main")
        self.assertEqual(cc.resolve_base(str(self.repo), "upstream/main"), "upstream/main")
        self.assertIsNone(cc.resolve_base(str(self.repo), "upstream/nowhere"))
        # With no merge base anywhere, the first ref found is kept, and the hook lets the push through.
        git(self.repo, "checkout", "-q", "--orphan", "alone")
        git(self.repo, "commit", "-q", "-m", "alone")
        self.assertEqual(cc.resolve_base(str(self.repo), None), "origin/main")
        self.assertEqual(self.pre("git push -u origin alone"), "")

    def push_and_score(self, branch, name=None, text=None):
        """Commit an edit (or nothing), move the branch's remote-tracking ref to it and read the score."""
        if name:
            (self.repo / name).write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "push")
        git(self.repo, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")
        return self.cli("--stops").stdout

    def test_a_banner_the_branch_moved_before_the_hold_is_not_scored_as_removed(self):
        # The branch moves a rule line that main already had. The diff adds it, so the hold flags it, and the
        # file at the merge base holds one copy too. Counted over the merge base, the untouched line read as
        # removed.
        git(self.repo, "checkout", "-q", "main")
        (self.repo / "m.py").write_text("a = 1\n# ==========\nb = 2\nc = 3\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "a rule line on main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "moves")
        (self.repo / "m.py").write_text("a = 1\nb = 2\n# ==========\nc = 3\n")
        git(self.repo, "commit", "-q", "-am", "move the rule line")
        reason = self.held(self.pre("git push -u origin moves"))
        self.assertIn("- m.py:3 banner or separator: # ==========", reason)
        self.assertEqual(self.pre("git push -u origin moves"), "")
        self.assertIn("moves: re-pushed; 0 of 1 flagged comments changed", self.push_and_score("moves"))
        self.assertIn("moves: re-pushed; 1 of 1 flagged comments changed",
                      self.push_and_score("moves", "m.py", "a = 1\nb = 2\nc = 3\n"))

    def test_a_rule_line_is_told_from_a_box_built_of_it(self):
        git(self.repo, "checkout", "-q", "-b", "boxes", "main")
        (self.repo / "n.py").write_text("# =====\ne = 5\n# =====\n# helpers\n# =====\nf = 6\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "a rule line and a box")
        reason = self.held(self.pre("git push -u origin boxes"))
        self.assertIn("2 of the 2 comments", reason)
        self.assertIn("- n.py:1 banner or separator: # =====\n", reason)
        self.assertIn("- n.py:3 banner or separator: # =====", reason)
        self.assertEqual(self.pre("git push -u origin boxes"), "")
        self.assertIn("boxes: re-pushed; 0 of 2 flagged comments changed", self.push_and_score("boxes"))
        # The bare line goes and the box stays. Its two rule rows are not the bare line still being there.
        self.assertIn("boxes: re-pushed; 1 of 2 flagged comments changed",
                      self.push_and_score("boxes", "n.py", "e = 5\n# =====\n# helpers\n# =====\nf = 6\n"))
        # The bare line stays and the box's title is reworded.
        self.assertIn("boxes: re-pushed; 1 of 2 flagged comments changed", self.push_and_score(
            "boxes", "n.py", "# =====\ne = 5\n# =====\n# Helpers for the parser.\n# =====\nf = 6\n"))
        self.assertIn("boxes: re-pushed; 2 of 2 flagged comments changed",
                      self.push_and_score("boxes", "n.py", "e = 5\n# Helpers for the parser.\nf = 6\n"))

    def test_a_banner_in_a_file_renamed_after_the_hold_is_followed(self):
        git(self.repo, "checkout", "-q", "-b", "renames", "main")
        (self.repo / "t.py").write_text("# ===== tools =====\n" + "".join(f"v{i} = {i}\n" for i in range(12)))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "tools")
        self.held(self.pre("git push -u origin renames"))
        self.assertEqual(self.pre("git push -u origin renames"), "")
        git(self.repo, "mv", "t.py", "u.py")
        self.assertIn("renames: re-pushed; 0 of 1 flagged comments changed", self.push_and_score("renames"))
        self.assertIn("renames: re-pushed; 1 of 1 flagged comments changed", self.push_and_score(
            "renames", "u.py", "".join(f"v{i} = {i}\n" for i in range(12))))

    def test_a_push_held_before_its_commit_exists_is_scored_over_the_merge_base(self):
        # `git commit -am x && git push` is held before the commit is made, so the commit that was held does not
        # carry the flagged banner and cannot say what else the file held.
        git(self.repo, "checkout", "-q", "main")
        (self.repo / "k.py").write_text("a = 1\n# ==========\nb = 2\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "a rule line on main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "late")
        (self.repo / "k.py").write_text("a = 1\n# ==========\nb = 2\n# ==========\n")
        reason = self.held(self.pre("git commit -qam z && git push -u origin late"))
        self.assertIn("- k.py:4 banner or separator: # ==========", reason)
        self.assertEqual(self.pre("git commit -qam z && git push -u origin late"), "")
        self.assertIn("late: re-pushed; 0 of 1 flagged comments changed", self.push_and_score("late"))
        self.assertIn("late: re-pushed; 1 of 1 flagged comments changed",
                      self.push_and_score("late", "k.py", "a = 1\n# ==========\nb = 2\n"))

    def moved_below(self, branch, name, odd):
        """main has a rule line near the top of a file; the branch moves it to the end before its first push.
        `odd` is a line in the middle of the file, outside the lines the diff shows. Returns the file with the
        rule line gone."""
        ten = b"".join(b"v%d = %d\n" % (i, i) for i in range(10))
        body = ten + odd + ten.replace(b"v", b"w")
        git(self.repo, "checkout", "-q", "main")
        (self.repo / name).write_bytes(b"a = 1\n# ==========\n" + body + b"z = 0\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "a rule line on main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "-b", branch)
        (self.repo / name).write_bytes(b"a = 1\n" + body + b"# ==========\nz = 0\n")
        git(self.repo, "commit", "-q", "-am", "move the rule line")
        reason = self.held(self.pre(f"git push -u origin {branch}"))
        self.assertIn(f"- {name}:23 banner or separator: # ==========", reason)
        self.assertEqual(self.pre(f"git push -u origin {branch}"), "")
        return b"a = 1\n" + body + b"z = 0\n"

    def test_a_banner_below_a_form_feed_is_found_on_its_recorded_line(self):
        # git numbers lines by newline. str.splitlines also breaks at a form feed, which put every later line one
        # off, so the moved banner was not found on its recorded line and was counted over the merge base.
        gone = self.moved_below("feeds", "p.py", b"\f\n")
        self.assertIn("feeds: re-pushed; 0 of 1 flagged comments changed", self.push_and_score("feeds"))
        (self.repo / "p.py").write_bytes(gone)
        self.assertIn("feeds: re-pushed; 1 of 1 flagged comments changed", self.push_and_score("feeds"))

    def test_a_file_with_a_byte_that_is_not_text_does_not_end_the_report(self):
        gone = self.moved_below("latin", "q.py", b"s = '\xe9'\n")
        self.assertIn("latin: re-pushed; 0 of 1 flagged comments changed", self.push_and_score("latin"))
        (self.repo / "q.py").write_bytes(gone)
        self.assertIn("latin: re-pushed; 1 of 1 flagged comments changed", self.push_and_score("latin"))

    def test_a_removed_banner_is_scored_beside_a_line_like_it(self):
        # A banner is often a bare rule line, and the file can hold the same line already. The score counts the
        # copies the pushed file holds beyond the ones that were there, besides the flagged ones, when the push
        # was held. So the line that was there before the branch neither hides a removal nor counts as one.
        git(self.repo, "checkout", "-q", "main")
        (self.repo / "r.py").write_text("a = 1\n# ==========\nb = 2\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "a rule line on main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "rules")
        (self.repo / "r.py").write_text("a = 1\n# ==========\nb = 2\n# ==========\nc = 3\n# ==========\nd = 4\n")
        (self.repo / "s.py").write_text("# =====\ne = 5\n# ===== tail =====\nf = 6\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "four banners")
        reason = self.held(self.pre("git push -u origin rules"))
        self.assertIn("4 of the 4 comments", reason)
        for line in ("- r.py:4 banner or separator: # ==========", "- r.py:6 banner or separator: # ==========",
                     "- s.py:1 banner or separator: # =====", "- s.py:3 banner or separator: # ===== tail ====="):
            self.assertIn(line + "\n", reason + "\n")
        self.assertEqual(self.pre("git push -u origin rules"), "")

        def pushed(name, text):
            (self.repo / name).write_text(text)
            git(self.repo, "commit", "-q", "--allow-empty", "-am", "push")
            git(self.repo, "update-ref", "refs/remotes/origin/rules", "HEAD")
            return self.cli("--stops").stdout

        self.assertIn("rules: re-pushed; 0 of 4 flagged comments changed",
                      pushed("r.py", (self.repo / "r.py").read_text()))
        self.assertIn("rules: re-pushed; 1 of 4 flagged comments changed",
                      pushed("r.py", "a = 1\n# ==========\nb = 2\nc = 3\n# ==========\nd = 4\n"))
        self.assertIn("rules: re-pushed; 2 of 4 flagged comments changed",
                      pushed("r.py", "a = 1\n# ==========\nb = 2\nc = 3\nd = 4\n"))
        # The bare rule line goes and the framed one stays: the text of the first is inside the second.
        self.assertIn("rules: re-pushed; 3 of 4 flagged comments changed",
                      pushed("s.py", "e = 5\n# ===== tail =====\nf = 6\n"))
        # A banner of three rows is matched whole, so with its title reworded the rule rows left behind do not
        # count as the banner still being there. A trailing comment matches at the end of its code line.
        cc = load_module()
        box = cc._rows("# =====\n# helpers\n# =====\n")
        self.assertEqual(box, ("# =====", "# helpers", "# ====="))
        self.assertEqual(cc._copies(box, "x = 1\n  # =====\n  # helpers\n  # =====\ny = 2\n"), 1)
        self.assertEqual(cc._copies(box, "x = 1\n# =====\n# Helpers for the parser.\n# =====\ny = 2\n"), 0)
        self.assertEqual(cc._copies(box, "x = 1\n# helpers\ny = 2\n"), 0)
        self.assertEqual(cc._copies(box, "# =====\n"), 0, "a file shorter than the comment holds no copy")
        # A block comment can hold a blank line, which the saved rows drop.
        self.assertEqual(cc._copies(cc._rows("/* =====\n\n   helpers */"), "x;\n/* =====\n\n   helpers */\ny;\n"), 1)
        self.assertEqual(cc._copies(cc._rows("# increment y"), "y = 2  # increment y\ny += 1  # increment y\n"), 2)
        self.assertEqual(cc._copies(cc._rows("# note"), "## note\nx = '# note'  # other\n"), 0)
        # A comment saved at the length limit can end part-way through a line.
        long = ("# first row", "# a last row that was cu")
        self.assertEqual(cc._copies(long, "# first row\n# a last row that was cut here\n", cut=True), 1)
        self.assertEqual(cc._copies(long, "# first row\n# a last row that was cut here\n"), 0)
        self.assertEqual(cc.UNIT_CHARS, 1500)

    def test_stops_reads_the_three_rules_apart(self):
        self.held(self.pre())
        [new] = self.checks()
        old = self.state / "stops" / "0000-earlier.json"
        old.write_text(json.dumps({"ts": "2026-11-26T00:00:00Z", "session": "sess-old", "repo": str(self.repo),
                                   "branch": "gone", "flags": 2, "repush": {"ts": "2026-11-26T00:01:00Z"},
                                   "flagged": [{"file": "app.py", "line": 2, "kind": "T",
                                                "comment": "# increment the counter"}]}))
        judged = self.state / "stops" / "0001-judged.json"
        judged.write_text(json.dumps({"ts": "2026-12-01T00:00:00Z", "session": "sess-977", "repo": str(self.repo),
                                      "branch": "went", "rule": "banner", "repush": {"ts": "2026-12-01T00:01:00Z"},
                                      "flagged": [{"file": "web.ts", "line": 1, "kind": "S",
                                                   "comment": "// ===== helpers ====="}]}))
        with (self.state / "checks.jsonl").open("a") as f:
            f.write(json.dumps({"ts": "2026-11-26T00:00:00Z", "session": "sess-old", "branch": "gone", "flags": 2,
                                "seconds": 90.0}) + "\n")
            f.write(json.dumps({"ts": "2026-12-01T00:00:00Z", "session": "sess-977", "branch": "went", "flags": 1,
                                "rule": "banner", "kinds": {"T": 0, "S": 1, "X": 0}, "seconds": 30.0}) + "\n")
        report = self.cli("--stops").stdout.splitlines()
        self.assertEqual(report[0], "holds, ruled-banner rule (since #977 was judged): 1 from 1 sessions; 1 with no "
                         "push recorded since the hold; 0 with at least one flagged comment changed in the pushed "
                         "branch")
        self.assertIn("session sess-one", report[1])
        self.assertEqual(report[2], "holds, banner rule (#977, judged and kept 2026-12-01): 1 from 1 sessions; 0 with "
                         "no push recorded since the hold; 0 with at least one flagged comment changed in the pushed "
                         "branch")
        self.assertIn("session sess-977", report[3])
        self.assertEqual(report[4], "holds, earlier rule (#911, every flag): 1 from 1 sessions; 0 with no push "
                         "recorded since the hold; 0 with at least one flagged comment changed in the pushed branch")
        self.assertIn("session sess-old", report[5])
        self.assertIn("gone: re-pushed; no pushed copy of the branch here", report[5])
        # Each named rule reads the median of the checks made under it, not of every check on record.
        took = new["seconds"]
        mid, top = sorted([took, 30.0, 90.0])[1], max(took, 90.0)
        self.assertEqual(report[6], f"checks: 3, median {mid:.1f} s, max {top:.1f} s")
        self.assertEqual(report[7], f"checks under the ruled-banner rule: 1, median {took:.1f} s, max {took:.1f} s; "
                         "flagged: restates the code 2, banner or separator 1, commented-out code 0")
        self.assertEqual(report[8], "checks under the banner rule: 1, median 30.0 s, max 30.0 s; flagged: restates "
                         "the code 0, banner or separator 1, commented-out code 0")
        self.assertEqual(len(report), 9)
        self.assertFalse([line for line in report if line.startswith("trial")], "the trial is judged: no count")

    def test_a_hold_after_the_trial_asks_for_nothing(self):
        # #977 was judged on 2026-12-01. A hold made after it asks for no report line, however many came before.
        d = self.state / "stops"
        d.mkdir(parents=True, exist_ok=True)
        for n in range(12):
            (d / f"t{n:02d}.json").write_text(json.dumps({"ts": f"2026-12-01T00:{n:02d}:00Z", "session": f"s{n}",
                                                          "repo": str(self.repo), "branch": f"b{n}",
                                                          "rule": "banner", "flagged": []}))
        reason = self.held(self.pre())
        self.assertIn("carry on, with nothing to report or ask.", reason)
        self.assertNotIn("due", reason)
        self.assertNotIn("final report", reason)
        report = self.cli("--stops").stdout
        self.assertIn("holds, ruled-banner rule (since #977 was judged): 1 from 1 sessions;", report)
        self.assertIn("holds, banner rule (#977, judged and kept 2026-12-01): 12 from 12 sessions;", report)
        self.assertNotIn("judge it on issue", report)

    def test_branch_tidied_after_the_last_read_is_scored_on_the_merged_head(self):
        self.held(self.pre())
        self.assertEqual(self.pre(), "")
        git(self.repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        self.assertIn("0 of 1 flagged comments changed (remote-tracking ref, read ", self.cli("--stops").stdout)
        # The session tidies and pushes after that read, then the pull request merges and the remote branch is
        # deleted before the next read: no pushed copy of the branch is left here.
        web = self.repo / "web.ts"
        web.write_text(web.read_text().replace("// ===== helpers =====\n", ""))
        git(self.repo, "commit", "-q", "-am", "tidy")
        tidy = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.repo, "update-ref", "-d", "refs/remotes/origin/feature")
        self.assertIn("0 of 1 flagged comments changed (remote-tracking ref, read ", self.cli("--stops").stdout,
                      "with no merged pull request the saved outcome stands")
        early = dict(self.env, FAKE_GH_MERGED_HEAD=tidy, FAKE_GH_MERGED_AT="2000-01-01T00:00:00Z")
        self.assertIn("0 of 1 flagged comments changed (remote-tracking ref, read ", self.cli("--stops", env=early).stdout,
                      "a pull request merged before the hold is not this hold's outcome")
        report = self.cli("--stops", env=dict(self.env, FAKE_GH_MERGED_HEAD=tidy)).stdout
        self.assertIn("feature: re-pushed; 1 of 1 flagged comments changed (merged pull request #7 head, read ", report)
        self.assertIn("1 with at least one flagged comment changed in the pushed branch", report)
        self.assertIn("1 of 1 flagged comments changed (merged pull request #7 head, read ", self.cli("--stops").stdout,
                      "the merged read is saved into the hold's record")

    def test_a_stalled_git_lets_the_push_through(self):
        bindir = self.tmp / "slow-bin"
        bindir.mkdir()
        slow = bindir / "git"
        slow.write_text(f"#!{sys.executable}\nimport os, sys, time\n"
                        f"if os.environ.get('SLOW_GIT') in sys.argv[1:]:\n    time.sleep(120)\n"
                        f"os.execv({shutil.which('git')!r}, ['git', *sys.argv[1:]])\n")
        slow.chmod(0o755)
        env = dict(self.env, PATH=f"{bindir}{os.pathsep}{self.env['PATH']}", COMMENT_CHECK_GIT_TIMEOUT="2")
        started = time.monotonic()
        p = self.cli("--hook", env=dict(env, SLOW_GIT="merge-base"), stdin=self.pre_payload())
        self.assertEqual((p.returncode, p.stdout), (0, ""), p.stderr)
        self.assertIn("git merge-base timed out after 2s", p.stderr)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual((self.calls(), self.stops()), ([], []), "a stalled check labels and holds nothing")
        # The trial report reads through a stalled git too, keeping the outcome it read last.
        self.held(self.pre())
        git(self.repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        self.assertIn("0 of 1 flagged comments changed (remote-tracking ref, read ", self.cli("--stops").stdout)
        p = self.cli("--stops", env=dict(env, SLOW_GIT="show"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("0 of 1 flagged comments changed (remote-tracking ref, read ", p.stdout)

    def test_pushed_branch_and_main_go_through_unchecked(self):
        git(self.repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
        self.assertEqual(self.pre(), "")
        git(self.repo, "checkout", "-q", "main")
        self.assertEqual(self.pre("git push origin main"), "")
        self.assertEqual((self.calls(), self.checks()), ([], []))

    def test_checked_lines_are_what_the_push_sends(self):
        git(self.repo, "checkout", "-q", "-b", "wip", "main")
        (self.repo / "c.py").write_text("x = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c")
        (self.repo / "c.py").write_text("x = 1\n# ===== x =====\n")
        (self.repo / "new.py").write_text("# ===== y =====\ny = 1\n")
        # A plain push sends only the branch's commits: the edit and the new file stay unchecked.
        self.assertEqual(self.pre("git push -u origin wip"), "")
        self.assertEqual(self.pre("git commit -qm z && git push -u origin wip"), "", "an unstaged edit is not sent")
        self.assertEqual([r["checked"] for r in self.checks()], [0, 0])
        reason = self.held(self.pre("git commit -qam z && git push -u origin wip"))
        self.assertIn("- c.py:2 banner or separator: # ===== x =====", reason)
        self.assertNotIn("new.py", reason)
        shutil.rmtree(self.state)
        git(self.repo, "add", "c.py")
        reason = self.held(self.pre("git commit -qm z && git push -u origin wip"))
        self.assertIn("- c.py:2 banner or separator: # ===== x =====", reason, "a staged edit is sent")
        shutil.rmtree(self.state)
        reason = self.held(self.pre("git add -A && git commit -qm z && git push -u origin wip"))
        self.assertIn("- new.py:1 banner or separator: # ===== y =====", reason)

    def test_the_readers_git_config_does_not_hide_a_banner_from_the_hold(self):
        git(self.repo, "checkout", "-q", "-b", "config", "main")
        (self.repo / "sub").mkdir()
        (self.repo / "c.py").write_text("# ===== committed =====\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c")
        (self.repo / "sub" / "new.py").write_text("# ===== untracked =====\n")
        for setting in ("diff.noprefix=true", "diff.mnemonicPrefix=true", "diff.relative=true", "diff.external=true"):
            name, value = setting.split("=")
            git(self.repo, "config", name, value)
            with self.subTest(setting=setting):
                reason = self.held(self.pre("git add -A && git commit -qm z && git push -u origin config",
                                            cwd=self.repo / "sub"))
                self.assertIn("- c.py:1 banner or separator: # ===== committed =====", reason)
                self.assertIn("- sub/new.py:1 banner or separator: # ===== untracked =====", reason)
            git(self.repo, "config", "--unset", name)
            shutil.rmtree(self.state, ignore_errors=True)

    def test_push_folder_comes_from_the_command_or_its_script(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        script = self.tmp / "ship.sh"
        script.write_text(f'set -e\nR={self.repo}\ncd "$R"\ngit push -u origin feature\n')
        cases = {"cd": f"cd {self.repo} && git push -u origin feature",
                 "git -C": f"git -C {self.repo} push -u origin feature",
                 "variable": f'R={self.repo}; cd "$R" && git push',
                 "script": f"bash {script}",
                 "relative script": "bash ../ship.sh"}
        for name, command in cases.items():
            shutil.rmtree(self.state, ignore_errors=True)
            self.held(self.pre(command, cwd=elsewhere), name)
        unresolved = {"cd this parser cannot read": ('cd "$(mktemp -d)" && git push', self.repo),
                      "not a repository": ("git push", elsewhere)}
        for name, (command, cwd) in unresolved.items():
            shutil.rmtree(self.state, ignore_errors=True)
            self.assertEqual(self.pre(command, cwd=cwd), "", name)

    def test_commands_that_are_not_a_push_go_through(self):
        for command in ("git status", "git push --dry-run origin feature", "git push origin --delete feature",
                        'git commit -m "note: git push later"', "echo push", "bash missing.sh"):
            self.assertEqual(self.pre(command), "", command)
        self.assertEqual(self.calls(), [])

    def test_failures_and_the_off_switch_let_the_push_through(self):
        self.assertEqual(self.pre(env=dict(self.env, HOOK_DISABLED="x,pre:bash:comment-check")), "")
        self.assertEqual(self.calls(), [])
        self.held(self.pre(env=dict(self.env, HOOK_DISABLED="post:bash:comment-check")), "the post switch is not this one")
        shutil.rmtree(self.state)
        self.assertEqual(self.pre(env=dict(self.env, FAKE_CLAUDE_MODE="fail")), "")
        self.assertEqual(self.stops(), [], "a failed check holds nothing, so the next push is checked")
        self.assertGreaterEqual(self.checks()[0]["errors"], 1)
        unwritable = dict(self.env, COMMENT_CHECK_STATE=str(self.repo / "README.md" / "state"))
        self.assertEqual(self.pre(env=unwritable), "")

    def assert_scoring_report(self, rec, changed):
        self.state.joinpath("stops").mkdir(parents=True)
        self.state.joinpath("stops", "scoring.json").write_text(json.dumps(rec))
        report = self.cli("--stops")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn(f"{changed} of 1 flagged comments changed", report.stdout)
        self.assertIn(f"{changed} with at least one flagged comment changed in the pushed branch", report.stdout)

    def test_existing_destination_copy_cannot_replace_removed_flag(self):
        banner = "    # ===== Constants =====\n"
        source = "def parse():\n" + banner + "    return None\n"
        other = "def unrelated():\n" + banner + "    return None\n"
        rec = self.saved_hold({"module.py": source, "other.py": other},
                              [{"file": "module.py", "line": 2, "comment": banner.strip()}])
        (self.repo / "module.py").write_text(source.replace(banner, ""))
        (self.repo / "other.py").write_text(other + "\nunrelated_value = 1\n")
        self.assertEqual(self.score_record(rec)[:2], (1, 1))
        self.assert_scoring_report(rec, 1)

    def test_trailing_banner_survives_code_prefix_edit(self):
        source = "start = 0\nx = 1  # ===== Constants =====\nend = 0\n"
        rec = self.saved_hold({"module.py": source},
                              [{"file": "module.py", "line": 2, "comment": "# ===== Constants ====="}])
        (self.repo / "module.py").write_text(source.replace("x = 1", "x = 2"))
        self.assertEqual(self.score_record(rec)[:2], (0, 1))
        self.assert_scoring_report(rec, 0)

    def test_reindented_banner_survives_adjacent_code_edits(self):
        source = ("def parse():\n    start = 0\n    x = 1\n    # ===== Constants =====\n"
                  "    y = 2\n    return start\n")
        rec = self.saved_hold({"module.py": source},
                              [{"file": "module.py", "line": 4, "comment": "# ===== Constants ====="}])
        (self.repo / "module.py").write_text(source.replace("x = 1", "x = 10")
                                            .replace("    # =====", "        # =====").replace("y = 2", "y = 20"))
        self.assertEqual(self.score_record(rec)[:2], (0, 1))
        self.assert_scoring_report(rec, 0)

    def test_unique_banner_follows_reordered_definition(self):
        first = "def first():\n" + "".join(f"    v{i} = {i}\n" for i in range(20)) + "    return v19\n\n"
        second = "# ===== Second =====\ndef second():\n    return None\n"
        rec = self.saved_hold({"module.py": first + second},
                              [{"file": "module.py", "line": 24, "comment": "# ===== Second ====="}])
        (self.repo / "module.py").write_text(second + "\n" + first)
        self.assertEqual(self.score_record(rec)[:2], (0, 1))
        self.assert_scoring_report(rec, 0)

    def test_comment_only_block_survives_exact_git_rename(self):
        block = "# ===== Constants =====\n# TODO: add constants here\n"
        rec = self.saved_hold({"old.py": block},
                              [{"file": "old.py", "line": 1, "comment": block.rstrip("\n")}])
        git(self.repo, "mv", "old.py", "new.py")
        got = self.score_record(rec)
        self.assertEqual(git(self.repo, "diff", "--name-status", "-z", "-M", rec["head"], "HEAD").stdout,
                         "R100\0old.py\0new.py\0")
        self.assertEqual(got[:2], (0, 1))
        self.assert_scoring_report(rec, 0)

    def test_removed_banner_does_not_align_files_without_candidates(self):
        banner = "# ===== Constants ====="
        rec = self.saved_hold({"module.py": f"{banner}\nstart = 0\n", "other.py": "value = 1\n"},
                              [{"file": "module.py", "line": 1, "comment": banner}])
        (self.repo / "module.py").write_text("start = 0\n")
        (self.repo / "other.py").write_text("value = 2\n")
        self.score_record(rec)
        cc = load_module()
        with patch.object(cc, "_line_alignment", wraps=cc._line_alignment) as align:
            self.assertEqual(cc.outcome(rec)[:2], (1, 1))
        align.assert_not_called()


class Gate(Base):
    def gate(self, payload, path):
        env = dict(self.env, PATH=path)
        return subprocess.run(["sh", str(GATE)], check=False, input=payload, capture_output=True, text=True, env=env,
                              cwd=self.repo, timeout=60)

    def test_gate_skips_python_without_both_words(self):
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        marker = self.tmp / "python-started"
        fake_py = bin_dir / "python3"
        fake_py.write_text(f"#!/bin/sh\ncat >/dev/null\n: > '{marker}'\n")
        fake_py.chmod(0o755)
        path = f"{bin_dir}:/usr/bin:/bin"
        for payload in (self.payload(command="ls"), json.dumps({"tool_input": {"command": "gh issue create"}})):
            p = self.gate(payload, path)
            self.assertEqual((p.returncode, p.stdout), (0, ""))
            self.assertFalse(marker.exists())
        p = self.gate(self.payload(), path)
        self.assertEqual(p.returncode, 0)
        self.assertTrue(marker.exists(), "a pr create payload must reach Python")
        marker.unlink()
        self.gate(self.pre_payload(command="ls -la"), path)
        self.assertFalse(marker.exists(), "a command that names no push or script stays in the shell")
        for command in ("git push -u origin feature", "bash /tmp/ship.sh"):
            self.gate(self.pre_payload(command=command), path)
            self.assertTrue(marker.exists(), f"{command!r} before the command must reach Python")
            marker.unlink()

    def test_gate_end_to_end_and_fails_open(self):
        path = f"{Path(sys.executable).parent}:/usr/bin:/bin"
        out = json.loads(self.gate(self.payload(), path).stdout)
        self.assertIn("3 of the 7", out["hookSpecificOutput"]["additionalContext"])
        held = json.loads(self.gate(self.pre_payload(), path).stdout)["hookSpecificOutput"]
        self.assertEqual(held["permissionDecision"], "deny")
        bin_dir = self.tmp / "bin2"
        bin_dir.mkdir()
        broken = bin_dir / "python3"
        broken.write_text("#!/bin/sh\ncat >/dev/null\necho broken >&2\nexit 9\n")
        broken.chmod(0o755)
        p = self.gate(self.payload(), f"{bin_dir}:/usr/bin:/bin")
        self.assertEqual((p.returncode, p.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
