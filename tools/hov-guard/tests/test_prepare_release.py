"""Black-box tests of release preparation. Only disposable local repositories."""

import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch as replace

SCRIPT = Path(__file__).resolve().parents[1] / "prepare_release.py"
PLUGIN = "plugins/lantern"
MANIFEST = PLUGIN + "/.claude-plugin/plugin.json"
VERSION = PLUGIN + "/VERSION"
NOTES = PLUGIN + "/docs/release-notes/"
OLD = NOTES + "v1.0.1.md"
NEW = NOTES + "v1.0.2.md"
CARD = ".claude-plugin/marketplace.json"
SUITE = PLUGIN + "/tests/ci.sh"
FIRST = "Open saved files directly from the sidebar."
EXTRA = "Recent searches now appear in chronological order."
FEATURE = "Keep your place when switching between folders."
META = '{ "name":"lantern", "version" : "1.0.1", "description":"Version 1.0.1" }\n'


class CandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.env.pop("GITHUB_EVENT_PATH", None)  # CI's own PR title is not a fixture.
        self.git("init", "-q", "--template=", "-b", "topic")
        for script in ("plugin-tag.sh", "plugin-ci.sh", "check-release-notes.sh"):
            file = "release/scripts/" + script
            self.put(file, (SCRIPT.parents[2] / file).read_text())
            (self.root / file).chmod(0o755)
        self.put(VERSION, "1.0.1\n")
        self.put(MANIFEST, META)
        self.put(PLUGIN + "/skills/lantern/SKILL.md", "# Lantern\n")
        self.put(OLD, "## Highlights\n- " + FIRST + "\n")
        self.put(
            CARD, '{"plugins":[{"name":"lantern","metadata":{"version":"1.0.1"}}]}\n'
        )
        self.base = self.commit()

    def put(self, name: str, body: str) -> None:
        f = self.root / name
        f.parent.mkdir(exist_ok=True, parents=True)
        f.write_text(body)
        if name == SUITE:
            f.chmod(0o755)

    def git(self, *args: str, data: bytes = b"") -> str:
        return (
            subprocess.check_output(
                ["git", *args], cwd=self.root, env=self.env, input=data
            )
            .decode()
            .strip()
        )

    def commit(self, subject: str = "fixture") -> str:
        self.git("add", "-A")
        self.git(
            "-c",
            "user.name=Example",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            subject,
        )
        return self.git("rev-parse", "HEAD")

    def run_cli(
        self,
        *extra: str,
        base_flag: str = "--base",
        version: str = "1.0.2",
        highlight: str | None = FEATURE,
        plugin: str = "lantern",
        output: str | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        result = subprocess.run(
            [
                sys.executable,
                "-IB",
                str(SCRIPT),
                plugin,
                version,
                base_flag,
                self.base,
                *([] if highlight is None else ["--highlight", highlight]),
                *([] if output is None else ["--output-dir", output]),
                *extra,
            ],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertNotIn(b"Traceback", result.stderr)
        return result

    def blocked(self, reason: str, **kwargs: str) -> None:
        result = self.run_cli(**kwargs)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertIn(reason, result.stderr.decode())

    def apply(self) -> None:
        refs = self.git("show-ref")
        head = self.git("rev-parse", "HEAD")
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(self.git("show-ref"), refs)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.git("apply", "--index", "-", data=result.stdout)
        self.assertIn(head, result.stderr.decode())
        self.assertIn(self.git("write-tree"), result.stderr.decode())
        self.assertEqual(
            set(self.git("diff", "--name-only", "--cached").splitlines()),
            {VERSION, MANIFEST, NEW},
        )
        self.assertEqual((self.root / VERSION).read_bytes(), b"1.0.2\n")

    def queued_repo(self) -> None:
        self.git("remote", "add", "origin", "https://github.com/example/plugins.git")
        self.put(
            CARD,
            '{"plugins":[{"name":"lantern","metadata":{"version":"1.0.1"},'
            '"source":{"source":"git-subdir","path":"plugins/lantern",'
            '"url":"https://github.com/example/plugins.git","sha":"'
            + self.base
            + '"}}]}',
        )
        self.base = self.commit()

    def plan(self, *, success: bool = True) -> str:
        result = subprocess.run(
            [
                sys.executable,
                "-IB",
                str(SCRIPT.with_name("allocate_release.py")),
                "plan",
                "lantern",
            ],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            check=False,
            text=True,
            timeout=30,
        )
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        return result.stdout.strip() if success else result.stderr

    def test_older_unnoted_fix_cannot_ride_an_unrelated_release(self) -> None:
        self.queued_repo()
        self.put(PLUGIN + "/cli.py", "print('model')\n")
        self.git("add", "-A")
        self.git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "fix: report actual model",
        )
        prior = self.git("rev-parse", "HEAD")
        self.put(NOTES + "pending/new.patch.md", f"## Highlights\n- {FEATURE}\n")
        self.commit()
        self.assertIn(prior, self.plan(success=False))
        self.put(
            NOTES + f"pending/{prior}.patch.md",
            f"## Highlights\n- {EXTRA}\n\n## Upgrade\nUse requested model.\n",
        )
        self.commit()
        tree = self.plan().split()[1]
        self.assertIn("Use requested model.", self.git("show", f"{tree}:{NEW}"))
        self.git("tag", "lantern--v1.0.2")
        self.assertIn("tag", self.plan(success=False))

    def test_concurrent_notes_merge_without_a_version_and_allocate_once(self) -> None:
        self.queued_repo()
        self.put(
            NOTES + "pending/sidebar.patch.md",
            f"## Highlights\n- {EXTRA}\n\n## Upgrade\nRefresh the index.\n",
        )
        left = self.commit()
        self.git("switch", "-q", "-c", "second", self.base)
        self.put(
            NOTES + "pending/folders.minor.md",
            f"## Highlights\n- {FEATURE}\n\n## Details\nFolder history.\n",
        )
        right = self.commit()
        trees = []
        for first, second in [(left, right), (right, left)]:
            self.git("switch", "-q", "--detach", first)
            self.git(
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.invalid",
                "merge",
                "-q",
                second,
            )
            before = self.git("rev-parse", "HEAD")
            version, tree = self.plan().split()
            self.assertEqual(self.plan(), f"{version} {tree}")
            self.assertEqual(self.git("status", "--porcelain"), "")
            self.assertEqual(self.git("rev-parse", "HEAD"), before)
            self.assertEqual(version, "1.1.0")
            self.assertEqual(self.git("show", f"{tree}:{VERSION}"), version)
            self.assertEqual(
                self.git("show", f"{tree}:{MANIFEST}"),
                META.replace('"1.0.1"', '"1.1.0"').strip(),
            )
            body = self.git("show", f"{tree}:{NOTES}v1.1.0.md")
            self.assertEqual(body.count("## Highlights"), 1)
            for text in [
                FEATURE,
                EXTRA,
                "## Upgrade\nRefresh the index.",
                "## Details\nFolder history.",
            ]:
                self.assertEqual(body.count(text), 1)
            self.assertEqual(self.git("ls-tree", tree, "--", NOTES + "pending"), "")
            trees.append(tree)
        self.assertEqual(trees[0], trees[1])
        self.git(
            "apply",
            "--index",
            "-",
            data=self.git("diff", "HEAD", trees[0]).encode() + b"\n",
        )
        self.commit()
        self.assertEqual(self.plan(), "")

    def plugin_ci(self, base: str, *, success: bool) -> str:
        result = subprocess.run(
            ["bash", str(SCRIPT.parents[2] / "release/scripts/plugin-ci.sh"), PLUGIN],
            cwd=self.root,
            env={**self.env, "BASE_SHA": base},
            capture_output=True,
            check=False,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            result.returncode, 0 if success else 1, result.stdout + result.stderr
        )
        return result.stderr

    def pr_title(self, title: str) -> None:
        event = self.root.with_name(self.root.name + "-event.json")
        self.addCleanup(event.unlink, missing_ok=True)
        event.write_text(json.dumps({"pull_request": {"title": title}}))
        self.env["GITHUB_EVENT_PATH"] = str(event)

    def test_a_shipped_fix_needs_its_own_note_before_the_merge(self) -> None:
        self.queued_repo()
        skill = PLUGIN + "/skills/lantern/SKILL.md"
        queued = f"## Highlights\n- {EXTRA}\n"
        self.put(NOTES + "pending/other.patch.md", queued)
        base = self.commit("feat: somebody else's queued change")

        self.put(skill, "# Lantern\nNew step.\n")
        fix = self.commit("fix(lantern): Keep the wick lit, even in rain")
        error = self.plugin_ci(base, success=False)
        self.assertIn(NOTES + "pending/keep-the-wick-lit-even.patch.md", error)
        self.assertIn("lantern release note check failed", error)
        # The same commit is what the release bot stops on after the merge.
        self.assertIn(fix, self.plan(success=False))

        # Rewording somebody else's queued note does not announce this fix.
        self.put(NOTES + "pending/other.patch.md", queued + f"- {FEATURE}\n")
        self.commit("docs: reword")
        self.plugin_ci(base, success=False)

        # The printed example is not a note: somebody has to write the sentence.
        example = error.partition("## Highlights")[2].partition("Format:")[0]
        note = NOTES + "pending/wick.patch.md"
        self.put(note, "## Highlights" + example)
        self.commit("docs: paste the example")
        self.plugin_ci(base, success=False)

        self.put(note, f"## Highlights\n- {FEATURE}\n")
        self.commit("docs: add the note")
        self.plugin_ci(base, success=True)

    def test_the_suggested_note_is_never_somebody_elses(self) -> None:
        self.queued_repo()
        for name in ("mend.patch.md", "mend-2.patch.md"):
            self.put(NOTES + "pending/" + name, f"## Highlights\n- {EXTRA}\n")
        base = self.commit("fix: queued")
        self.put(PLUGIN + "/skills/lantern/SKILL.md", "# Lantern\nNew step.\n")
        self.put(VERSION, "1.0.1\n\n")  # Not a version bump.
        self.commit("fix: Mend")
        self.assertIn("pending/mend-3.patch.md", self.plugin_ci(base, success=False))

    def test_a_fix_with_an_empty_queue_is_not_left_waiting_unseen(self) -> None:
        self.queued_repo()
        base = self.git("rev-parse", "HEAD")
        self.put(PLUGIN + "/skills/lantern/SKILL.md", "# Lantern\nNew step.\n")
        self.commit("feat!: New step")
        self.assertIn("pending/new-step.minor.md", self.plugin_ci(base, success=False))
        self.assertEqual(self.plan(), "")  # The bot sees nothing to do.
        self.put(VERSION, "2.0.0\n")
        self.put(MANIFEST, META.replace('"1.0.1"', '"2.0.0"', 1))
        self.put(NOTES + "v2.0.0.md", f"## Highlights\n- {FEATURE}\n")
        self.commit("chore: explicit major")
        self.plugin_ci(base, success=True)

    def test_the_pr_title_decides_not_the_commits_under_it(self) -> None:
        self.queued_repo()
        base = self.git("rev-parse", "HEAD")
        self.put(PLUGIN + "/skills/lantern/SKILL.md", "# Lantern\nReworded.\n")
        self.commit("wip")
        self.pr_title("perf: Load the skill faster")
        self.assertIn(
            "load-the-skill-faster.patch.md", self.plugin_ci(base, success=False)
        )
        self.pr_title("refactor(lantern): same skill, fewer words")
        self.plugin_ci(base, success=True)

    def test_an_instruction_change_needs_a_note_whatever_its_title(self) -> None:
        # The rule text agents read is what a plugin does (#1547 was a docs PR).
        self.queued_repo()
        base = self.git("rev-parse", "HEAD")
        self.put(PLUGIN + "/skills/lantern/SKILL.md", "# Lantern\nNever at noon.\n")
        self.commit("chore: draft")
        for title, name in {
            "docs(lantern rule): never light it at noon": "never-light-it-at-noon",
            "Fix: Light it later": "light-it-later",
            "Never light it at noon": "never-light-it-at-noon",
            "chore!: drop noon": "drop-noon",
            'Revert "feat: noon"': "revert-feat-noon",
            "Merge the noon rules": "merge-the-noon-rules",
            "Featured skill rename": "featured-skill-rename",
        }.items():
            self.pr_title(title)
            error = self.plugin_ci(base, success=False)
            self.assertIn(f"pending/{name}.patch.md", error, title)
        self.pr_title("feat(lantern)!: noon")
        self.assertIn("pending/noon.minor.md", self.plugin_ci(base, success=False))
        for kind in ("chore", "refactor", "test", "ci(plugins)", "build", "style"):
            self.pr_title(f"{kind}: nothing to see")
            self.plugin_ci(base, success=True)

    def test_changes_nobody_receives_need_no_note(self) -> None:
        self.queued_repo()
        base = self.git("rev-parse", "HEAD")
        self.put(PLUGIN + "/tests/test_wick.py", "assert True\n")
        self.put(PLUGIN + "/README.md", "# Lantern\n")
        self.commit("fix: flaky wick test")
        self.plugin_ci(base, success=True)
        # A plugin the marketplace does not list yet has nobody to tell.
        self.put(CARD, '{"plugins":[]}\n')
        base = self.commit("chore: unlist")
        self.put(PLUGIN + "/skills/lantern/SKILL.md", "# Lantern\nNew step.\n")
        self.commit("fix: step")
        self.plugin_ci(base, success=True)

    def test_a_branch_behind_main_is_judged_on_its_own_changes(self) -> None:
        self.queued_repo()
        fork = self.git("rev-parse", "HEAD")
        self.put(PLUGIN + "/skills/lantern/SKILL.md", "# Lantern\nMain moved.\n")
        self.put(NOTES + "pending/main.patch.md", f"## Highlights\n- {EXTRA}\n")
        moved = self.commit("fix: main moved")
        self.git("switch", "-q", "--detach", fork)
        self.put("README.md", "unrelated\n")
        self.commit("fix: something outside the plugin")
        self.plugin_ci(moved, success=True)

    def test_queued_migration_links_are_local_to_their_own_note(self) -> None:
        self.queued_repo()
        for name in ("a", "b"):
            self.put(
                NOTES + f"pending/{name}.patch.md",
                f"## Highlights\n- {FEATURE}\n\n## Upgrade\nSee [help][guide].\n\n[guide]: https://example.invalid/{name}\n",
            )
        self.commit()
        self.assertIn("inline links", self.plan(success=False))
        for name in ("a", "b"):
            self.put(
                NOTES + f"pending/{name}.patch.md",
                f"## Highlights\n- {FEATURE}\n\n## Upgrade\nSee [help](https://example.invalid/{name}).\n",
            )
        self.commit()
        body = self.git("show", f"{self.plan().split()[1]}:{NEW}")
        for name in ("a", "b"):
            self.assertIn(f"[help](https://example.invalid/{name})", body)

    def test_withdrawn_note_or_unclosed_fence_cannot_hide_an_upgrade(self) -> None:
        self.queued_repo()
        name = NOTES + "pending/a.patch.md"
        self.put(name, f"## Highlights\n- {FEATURE}\n")
        self.commit()
        tree = self.plan().split()[1]
        # The queued bump deletes the same note a withdrawal just removed.
        # That merges cleanly and looks like a manual bump unless identified.
        (self.root / name).unlink()
        (self.root / name).parent.rmdir()  # Git drops empty directories on checkout.
        withdrawn = self.commit()
        self.git(
            "apply",
            "--index",
            "-",
            data=self.git("diff", "HEAD", tree).encode() + b"\n",
        )
        self.commit()
        self.assertIn("stale", self.plugin_ci(withdrawn, success=False))
        self.git("switch", "-q", "--detach", withdrawn)
        self.put(name, f"## Highlights\n- {FEATURE}\n## Details\n```\n")
        self.put(
            NOTES + "pending/b.patch.md",
            f"## Highlights\n- {EXTRA}\n## Upgrade\nRestart.\n",
        )
        self.commit()
        self.assertIn("unclosed", self.plugin_ci(withdrawn, success=False))

    def test_queue_checks_the_actual_merge_not_just_the_original_plan(self) -> None:
        self.queued_repo()
        self.put(
            NOTES + "pending/a.patch.md",
            f"## Highlights\n- {EXTRA}\n\n## Upgrade\nUse the new path.\n",
        )
        first = self.commit()
        self.plugin_ci(self.base, success=True)
        version, tree = self.plan().split()
        self.assertEqual(version, "1.0.2")
        patch = self.git("diff", "HEAD", tree).encode() + b"\n"
        self.put(NOTES + "pending/b.patch.md", f"## Highlights\n- {FEATURE}\n")
        later = self.commit()
        current = self.plan().split()[1]
        self.git("apply", "--index", "-", data=patch)
        self.commit()
        self.assertIn("stale", self.plugin_ci(later, success=False))
        self.git("switch", "-q", "--detach", later)
        self.git(
            "apply",
            "--index",
            "-",
            data=self.git("diff", "HEAD", current).encode() + b"\n",
        )
        self.commit()
        self.plugin_ci(later, success=True)
        self.put(NEW, f"## Highlights\n- {EXTRA}\n- {FEATURE}\n")
        self.commit()
        self.assertIn("stale", self.plugin_ci(later, success=False))
        self.git("switch", "-q", "--detach", first)
        self.put(NOTES + "pending/bad.patch.md", "## Highlights\n- fix: title\n")
        self.commit()
        self.assertIn("raw commit subject", self.plugin_ci(first, success=False))

    def mirrored_plugin(self, name: str) -> dict[str, str]:
        prefix = f"plugins/{name}/"
        manifest = META.replace("lantern", name)
        originals = {"VERSION": "1.0.1\n", ".claude-plugin/plugin.json": manifest}
        if name == "skill-tuner":
            originals["plugin.json"] = manifest.replace("Version", "Mirror")
        elif name in ("product-video", "design-rails"):
            package = "@startupbros/product-video" if name == "product-video" else name
            originals["package.json"] = (
                f'{{\n  "name": "{package}",\n  "version" : "1.0.1",\n'
                '  "scripts": {"test": "node test-1.0.1.js"},\n'
                '  "description": "Keep 1.0.1",\n'
                '  "tool": {"version": "1.0.1"}\n}\n'
            )
        else:
            originals["pyproject.toml"] = (
                '[tool.sample]\nversion = "2.3.4"\n\n[project]\n'
                f'name = "{name}"\nversion = "1.0.1"\ndescription = "Keep 1.0.1"\n'
            )
            originals[name.replace("-", "_") + "/__init__.py"] = (
                '"""Keep the 1.0.1 history."""\n\n__version__ = "1.0.1"\n'
            )
        if name == "design-rails":
            originals["README.md"] = (
                'pnpm dlx "github:o/r#design-rails--v1.0.1&path:/p" posture .\n'
                "The tag design-rails--v1.0.1 fixed 1.0.1's scan.\n"
                'alias d=\'pnpm dlx "github:o/r#design-rails--v1.0.1&path:/p"\'\n'
            )
        for path, content in originals.items():
            self.put(prefix + path, content)
        self.put(prefix + f"skills/{name}/SKILL.md", "# Example\n")
        self.put(
            prefix + "tests/ci.sh", '#!/bin/sh\nprintf "tested="\ngit rev-parse HEAD\n'
        )
        (self.root / prefix / "tests/ci.sh").chmod(0o755)
        self.base = self.commit()
        expected = {
            prefix + path: content.replace('"1.0.1"', '"1.0.2"', 1)
            for path, content in originals.items()
        }
        expected[prefix + "VERSION"] = "1.0.2\n"
        if name == "design-rails":
            expected[prefix + "README.md"] = originals["README.md"].replace(
                "v1.0.1&path:", "v1.0.2&path:"
            )
        expected[prefix + "docs/release-notes/v1.0.2.md"] = (
            f"## Highlights\n- {FEATURE}\n"
        )
        return expected

    def check_mirrors(self, name: str) -> None:
        expected = self.mirrored_plugin(name)
        dest = self.root / "out"
        dest.mkdir(mode=0o700)
        patch = self.run_cli(plugin=name)
        bundle = self.run_cli("--bundle", plugin=name, output="out")
        self.assertEqual(patch.returncode, 0, patch.stderr)
        self.assertEqual(bundle.returncode, 0, bundle.stderr)
        path = dest / f"{name}--v1.0.2.bundle"
        commit, ref = self.git("bundle", "unbundle", str(path)).split()
        self.assertEqual(ref, "HEAD")
        self.assertIn(f"tested={commit}", bundle.stderr.decode().splitlines())
        self.assertEqual(self.git("rev-parse", commit + "^"), self.base)
        self.git("apply", "--index", "-", data=patch.stdout)
        self.assertEqual(
            self.git("write-tree"), self.git("rev-parse", commit + "^{tree}")
        )
        self.assertEqual(
            set(self.git("diff", "--cached", "--name-only").splitlines()), set(expected)
        )
        for file, content in expected.items():
            self.assertEqual((self.root / file).read_bytes(), content.encode())

    @unittest.skipUnless(sys.version_info >= (3, 11), "package metadata needs tomllib")
    def test_papercut_package_mirrors(self) -> None:
        self.check_mirrors("papercut")

    @unittest.skipUnless(sys.version_info >= (3, 11), "package metadata needs tomllib")
    def test_memory_dream_package_mirrors(self) -> None:
        self.check_mirrors("memory-dream")

    def test_skill_tuner_root_manifest(self) -> None:
        self.check_mirrors("skill-tuner")

    def test_product_video_package_mirror(self) -> None:
        self.check_mirrors("product-video")

    def test_design_rails_package_mirror(self) -> None:
        self.check_mirrors("design-rails")

    def test_node_package_mirror_refuses_bad_or_changed_metadata(self) -> None:
        self.mirrored_plugin("product-video")
        key = "plugins/product-video/package.json"
        original = (self.root / key).read_text()
        destination = self.root / "out"
        destination.mkdir(mode=0o700)
        self.put(key, original.replace("node test", "node other-test"))
        self.commit()
        self.blocked("review concurrent change", plugin="product-video", output="out")
        for body in (
            original.replace("@startupbros/product-video", "product-video"),
            original.replace('"1.0.1"', '"1.0.0"'),
            original.replace('"1.0.1"', "1"),
            original.replace("{", '{"version":"1.0.1",', 1),
            original.replace("{", '{"private":NaN,', 1),
            original[:-3],
        ):
            with self.subTest(body=body):
                self.put(key, body)
                self.base = self.commit()
                self.blocked("package.json", plugin="product-video", output="out")
                self.assertEqual(list(destination.iterdir()), [])

    def test_root_manifest_preserves_peer_description(self) -> None:
        self.mirrored_plugin("skill-tuner")
        key = "plugins/skill-tuner/plugin.json"
        peer = (self.root / key).read_text().replace("Mirror", "Peer description")
        self.put(key, peer)
        self.commit()
        result = self.run_cli(plugin="skill-tuner")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git("apply", "--index", "-", data=result.stdout)
        self.assertEqual(
            (self.root / key).read_text(), peer.replace('"1.0.1"', '"1.0.2"')
        )

    def test_root_manifest_behavior_change_needs_review(self) -> None:
        self.mirrored_plugin("skill-tuner")
        key = "plugins/skill-tuner/plugin.json"
        content = (self.root / key).read_text()
        self.put(key, content.replace("{", '{"skills":"./other",'))
        self.commit()
        self.blocked("review", plugin="skill-tuner")

    def test_ordinary_plugin_ignores_lookalike_files(self) -> None:
        self.put(PLUGIN + "/plugin.json", META)
        self.put(PLUGIN + "/pyproject.toml", '[project]\nversion = "1.0.1"\n')
        self.base = self.commit()
        self.apply()

    def test_missing_linked_and_competing_mirror_never_publish(self) -> None:
        self.mirrored_plugin("skill-tuner")
        folder = self.root / "out"
        folder.mkdir(mode=0o700)
        key = "plugins/skill-tuner/plugin.json"
        self.put(key, META.replace("lantern", "skill-tuner").replace("1.0.1", "1.0.3"))
        advanced = self.commit()
        self.blocked("review", plugin="skill-tuner", output="out")
        self.base = advanced
        self.blocked("version mismatch", plugin="skill-tuner", output="out")
        (self.root / key).rename(self.root / "peer")
        self.base = self.commit()
        self.blocked("plugin.json", plugin="skill-tuner", output="out")
        (self.root / key).symlink_to("../../peer")
        self.base = self.commit()
        self.blocked("link", plugin="skill-tuner", output="out")
        self.assertEqual(list(folder.iterdir()), [])

    @unittest.skipUnless(sys.version_info >= (3, 11), "package metadata needs tomllib")
    def test_reject_stale_ambiguous_and_dynamic_package_versions(self) -> None:
        self.mirrored_plugin("papercut")
        project = "plugins/papercut/pyproject.toml"
        module = "plugins/papercut/papercut/__init__.py"
        for path, body in (
            (project, '[project]\nname = "other"\nversion = "1.0.1"\n'),
            (project, '[project]\nname = "papercut"\nversion = "1.0.3"\n'),
            (
                project,
                '[project]\nname = "papercut"\nversion = "1.0.1"\n[other]\nversion = "1.0.1"\n',
            ),
            (
                project,
                '[tool.example]\nversion = "1.0.1"\n[project]\nname = "papercut"\n',
            ),
            (project, "[project]\nversion = ???\n"),
            (
                project,
                '[project]\nname = "papercut"\nversion = "1.0.1"\ndynamic = ["version"]\n',
            ),
            (
                project,
                '[project]\nname = "papercut"\nversion="1.0.1"\n[tool.other]\nversion = "1.0.1"\n',
            ),
            (module, '__version__ = "1.0.3"\n'),
            (module, '"""\n__version__ = "1.0.1"\n"""\nother = "1.0.1"\n'),
            (module, '__version__ = "1.0.1"\n__version__ = "1.0.2"\n'),
            (module, '__version__ = "1.0.1"\nraise RuntimeError()\n'),
            (module, "__version__ = (\n"),
        ):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as out:
                original = (self.root / path).read_text()
                try:
                    self.put(path, body)
                    self.base = self.commit()
                    self.blocked(Path(path).name, plugin="papercut", output=out)
                    self.assertEqual(list(Path(out).iterdir()), [])
                finally:
                    self.put(path, original)

    def test_suite_edit_to_mirror_blocks_the_bundle(self) -> None:
        self.mirrored_plugin("skill-tuner")
        self.put(
            "plugins/skill-tuner/tests/ci.sh",
            "#!/bin/sh\nprintf changed > plugin.json\n",
        )
        self.base = self.commit()
        folder = self.root / "out"
        folder.mkdir(mode=0o700)
        result = self.run_cli("--bundle", plugin="skill-tuner", output="out")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"candidate changed", result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(list(folder.iterdir()), [])

    def test_saved_patch_carries_the_checked_tree_and_applies_directly(self) -> None:
        folder = self.root / "private output"
        folder.mkdir(mode=0o700)
        original = self.run_cli()
        saved = self.run_cli(output=str(folder))
        self.assertEqual(saved.returncode, 0, saved.stderr)
        patch = folder / "lantern--v1.0.2.patch"
        self.assertEqual(list(folder.iterdir()), [patch])
        self.assertEqual(saved.stdout, os.fsencode(patch) + b"\n")
        self.assertEqual(patch.stat().st_mode & 0o777, 0o600)
        check = original.stderr.splitlines()[-1]
        self.assertEqual(saved.stderr.splitlines()[-1], check)
        self.assertEqual(patch.read_bytes(), check + b"\n\n" + original.stdout)
        self.git("apply", "--index", str(patch))
        self.assertEqual(
            check.decode(), f"checked parent={self.base} tree={self.git('write-tree')}"
        )

    def test_bundle_flag_keeps_the_existing_base_abbreviation(self) -> None:
        result = self.run_cli(base_flag="--b")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, self.run_cli().stdout)

    def test_bundle_imports_the_exact_commit_seen_by_ci(self) -> None:
        self.put(SUITE, '#!/bin/sh\nprintf "tested="\ngit rev-parse HEAD\n')
        self.base = self.commit()
        self.put("other", "peer commit\n")
        parent = self.commit()
        self.put(MANIFEST, "staged")
        self.git("add", MANIFEST)
        self.put(MANIFEST, "unstaged")
        self.put(NEW, "untracked")
        refs = self.git("show-ref")
        index = self.root / ".git/index"
        before = index.read_bytes()
        objects = self.git("cat-file", "--batch-all-objects", "--batch-check")
        dest = self.root / "private output"
        dest.mkdir(mode=0o700)
        result = self.run_cli("--bundle", output=str(dest))
        self.assertEqual(result.returncode, 0, result.stderr)
        bundle = dest / "lantern--v1.0.2.bundle"
        self.assertEqual(result.stdout, os.fsencode(bundle) + b"\n")
        self.assertEqual(list(dest.iterdir()), [bundle])
        self.assertEqual(bundle.stat().st_mode & 0o777, 0o600)
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(self.git("show-ref"), refs)
        self.assertEqual(
            self.git("cat-file", "--batch-all-objects", "--batch-check"), objects
        )
        self.assertEqual((self.root / MANIFEST).read_text(), "unstaged")
        self.assertEqual((self.root / NEW).read_text(), "untracked")

        # This receiver initially lacks even the parent. No producer alternates.
        self.git("init", "-q", "--template=", "receiver")
        self.root /= "receiver"
        missing = subprocess.run(
            ["git", "bundle", "verify", str(bundle)],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn(parent.encode(), missing.stderr)
        self.git("fetch", "-q", "--no-tags", "..", parent)
        self.git("bundle", "verify", str(bundle))
        log = result.stderr.decode().splitlines()
        (commit,) = [
            line.removeprefix("tested=") for line in log if line.startswith("tested=")
        ]
        self.assertEqual(self.git("bundle", "unbundle", str(bundle)), f"{commit} HEAD")
        self.assertEqual(
            self.git("rev-list", "--parents", "-1", commit), f"{commit} {parent}"
        )
        tree = self.git("rev-parse", f"{commit}^{{tree}}")
        self.assertEqual(
            log[-1], f"checked parent={parent} tree={tree} commit={commit}"
        )
        self.assertEqual(
            set(self.git("diff", "--name-only", parent, commit).splitlines()),
            {VERSION, MANIFEST, NEW},
        )
        self.assertEqual(
            self.git("show", f"{commit}:{NEW}"), "## Highlights\n- " + FEATURE
        )
        self.assertEqual(self.git("show", f"{commit}:other"), "peer commit")

    def test_bundle_requires_private_output_and_never_replaces_it(self) -> None:
        result = self.run_cli("--bundle")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"--bundle requires --output-dir", result.stderr)
        self.assertEqual(result.stdout, b"")
        dest = self.root / "out"
        dest.mkdir(mode=0o700)
        path = dest / "lantern--v1.0.2.bundle"
        path.write_bytes(b"peer")
        result = self.run_cli("--bundle", output="out")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"exists", result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(path.read_bytes(), b"peer")

    def test_no_bundle_after_failed_checks_or_late_tag(self) -> None:
        dest = self.root / "out"
        dest.mkdir(mode=0o700)
        for command, reason in (
            ("exit 42", b"tests/ci.sh failed"),
            (f'git -C "{self.root}" tag lantern--v1.0.2', b"absence of tag"),
        ):
            with self.subTest(command=command):
                self.put(SUITE, f"#!/bin/sh\n{command}\n")
                self.base = self.commit()
                result = self.run_cli("--bundle", output="out")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(list(dest.iterdir()), [])

    def test_output_rejects_occupied_names(self) -> None:
        for name in ("file", "directory", "link", "dangling"):
            with self.subTest(name=name):
                folder = self.root / name
                folder.mkdir(mode=0o700)
                target = folder / "lantern--v1.0.2.patch"
                if name == "file":
                    target.write_bytes(b"peer")
                elif name == "directory":
                    target.mkdir()
                else:
                    target.symlink_to(
                        self.root / (VERSION if name == "link" else "missing")
                    )
                prior = target.lstat()
                self.blocked("exists", output=name)
                self.assertEqual(target.lstat(), prior)
                self.assertEqual(list(folder.iterdir()), [target])
                self.assertFalse((self.root / "missing").exists())
                self.assertEqual((self.root / VERSION).read_bytes(), b"1.0.1\n")
                if name == "file":
                    self.assertEqual(target.read_bytes(), b"peer")

    def test_output_rejects_links_and_shared_directories(self) -> None:
        folder = self.root / "real"
        folder.mkdir(mode=0o700)
        (folder / "nested").mkdir(mode=0o700)
        (self.root / "alias").symlink_to(folder)
        self.blocked("nonempty directory", output="")
        for name in ("alias", "alias/nested", "real/../real", "missing"):
            self.blocked("no candidate", output=name)
        folder.chmod(0o755)
        self.blocked("private", output="real")
        self.assertEqual(list(folder.iterdir()), [folder / "nested"])
        self.assertEqual(list((folder / "nested").iterdir()), [])

    def test_trailing_line_break_in_output_path(self) -> None:
        for suffix in ("\r", "\n"):
            folder = self.root / ("private" + suffix)
            folder.mkdir(mode=0o700)
            self.blocked("line breaks", output=folder.name)
            self.assertEqual(list(folder.iterdir()), [])

    def test_patch_mode_is_private_and_readable_even_with_strict_umask(self) -> None:
        api = runpy.run_path(str(SCRIPT))
        with api["private_directory"](self.root) as fd:
            previous = os.umask(0o777)
            try:
                path = api["save_patch"](self.root, fd, "test", "checked", b"patch")
            finally:
                os.umask(previous)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.read_bytes(), b"checked\n\npatch")

    def test_directory_swap_during_link_is_not_reported_as_success(self) -> None:
        out = self.root / "out"
        moved = self.root / "moved"
        out.mkdir(mode=0o700)
        link = os.link

        def race(
            src: str, name: str, *, dst_dir_fd: int, follow_symlinks: bool
        ) -> None:
            out.rename(moved)
            out.mkdir(mode=0o700)
            (out / name).write_bytes(b"peer")
            link(src, name, dst_dir_fd=dst_dir_fd, follow_symlinks=follow_symlinks)

        api = runpy.run_path(str(SCRIPT))
        with (
            api["private_directory"](out) as fd,
            replace.object(os, "link", race),
            self.assertRaisesRegex(api["PublicationUncertain"], "cannot verify"),
        ):
            api["save_patch"](out, fd, "test", "checked", b"patch")
        self.assertEqual((out / "test.patch").read_bytes(), b"peer")
        self.assertEqual((moved / "test.patch").read_bytes(), b"checked\n\npatch")

    def test_failed_check_never_exposes_output(self) -> None:
        out = self.root / "out"
        out.mkdir(mode=0o700)
        self.put(SUITE, "#!/bin/sh\nexit 42\n")
        self.base = self.commit()
        self.blocked("tests/ci.sh failed", output="out")
        self.assertEqual(list(out.iterdir()), [])

    def test_late_writer_wins(self) -> None:
        out = self.root / "out"
        out.mkdir(mode=0o700)
        path = out / "lantern--v1.0.2.patch"
        self.put(SUITE, f'#!/bin/sh\nset -eC\nprintf peer > "{path}"\n')
        self.base = self.commit()
        self.blocked("exists", output="out")
        self.assertEqual(path.read_bytes(), b"peer")

    def test_simultaneous_saves_publish_one_whole_patch(self) -> None:
        out = self.root / "out"
        out.mkdir(mode=0o700)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(self.run_cli, highlight=line, output="out")
                for line in (EXTRA, FEATURE)
            ]
            results = [job.result() for job in jobs]
        self.assertEqual(sorted(r.returncode for r in results), [0, 1])
        winner = next(i for i, r in enumerate(results) if r.returncode == 0)
        self.assertEqual(results[1 - winner].stdout, b"")
        self.assertIn(b"exists", results[1 - winner].stderr)
        (patch,) = out.iterdir()
        self.git("apply", "--index", str(patch))
        self.assertEqual(
            (self.root / NEW).read_text(),
            "## Highlights\n- " + (EXTRA, FEATURE)[winner] + "\n",
        )
        self.assertIn(self.git("write-tree").encode(), results[winner].stderr)

    def test_current_listing_no_carry(self) -> None:
        self.apply()
        self.assertEqual(
            (self.root / MANIFEST).read_text(), META.replace('"1.0.1"', '"1.0.2"')
        )
        self.assertEqual(
            (self.root / NEW).read_text(), "## Highlights\n- " + FEATURE + "\n"
        )

    def test_advanced_base_preserves_peer_and_newly_required_bullets(self) -> None:
        self.put(CARD, (self.root / CARD).read_text().replace("1.0.1", "1.0.0"))
        self.base = self.commit()
        self.put(
            OLD,
            (self.root / OLD).read_text()
            + "* "
            + EXTRA
            + "\n\n## Details\n- Not a Highlight\n",
        )
        self.put(MANIFEST, META.replace("Version", "Peer version"))
        self.put("unrelated", "peer\n")
        self.commit()
        self.apply()
        self.assertEqual(
            (self.root / MANIFEST).read_text(),
            META.replace("Version", "Peer version").replace('"1.0.1"', '"1.0.2"'),
        )
        self.assertEqual(
            (self.root / NEW).read_text(),
            f"## Highlights\n- {FEATURE}\n- {FIRST}\n- {EXTRA}\n",
        )

    def test_highlight_cli_carries_prior_heading_without_space(self) -> None:
        self.put(CARD, (self.root / CARD).read_text().replace("1.0.1", "1.0.0"))
        self.put(OLD, f"##Highlights\n- {FIRST}\n")
        self.base = self.commit()
        self.apply()
        self.assertEqual(
            (self.root / NEW).read_text(), f"## Highlights\n- {FEATURE}\n- {FIRST}\n"
        )

    def test_uncommitted_work_is_neither_used_nor_touched(self) -> None:
        self.put(MANIFEST, "staged")
        self.git("add", MANIFEST)
        self.put(MANIFEST, "unstaged")
        self.put(NEW, "untracked")
        index = self.git("write-tree")
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertNotIn(b"staged", result.stdout)
        self.assertEqual(self.git("write-tree"), index)
        self.assertEqual((self.root / MANIFEST).read_text(), "unstaged")
        self.assertEqual((self.root / NEW).read_text(), "untracked")

    def test_input_and_release_validation(self) -> None:
        self.blocked("plugin", plugin="../lantern")
        self.blocked("version", version="1.0.0")
        self.blocked("raw commit subject", highlight="feat: developer subject")
        self.blocked("Highlight", highlight=FEATURE + "\n## Details")
        self.base = "a" * 40
        self.blocked("base")

    def test_competing_version(self) -> None:
        self.put(VERSION, "1.0.2\n")
        self.put(MANIFEST, META.replace("1.0.1", "1.0.2"))
        self.commit()
        self.blocked("version")

    def test_exclusive_notes_and_tag(self) -> None:
        self.put(NEW, "another draft")
        self.base = self.commit()
        self.blocked("already")
        self.git("tag", "lantern--v1.0.3")
        self.blocked("tag", version="1.0.3")

    def test_malformed_history(self) -> None:
        self.put(CARD, "not JSON")
        self.base = self.commit()
        self.blocked("marketplace")
        self.put(CARD, '{"plugins":[]}')
        self.put(MANIFEST, META.replace("{", '{"version":"0.1.0",'))
        self.base = self.commit()
        self.blocked("duplicate")

    def test_no_link_writes(self) -> None:
        (self.root / VERSION).rename(self.root / "peer")
        (self.root / VERSION).symlink_to("../../peer")
        self.base = self.commit()
        self.blocked("link")
        self.assertEqual((self.root / "peer").read_text(), "1.0.1\n")

    def test_incompatible_advance_requires_review(self) -> None:
        self.put(OLD, f"## Highlights\n- {EXTRA}\n")
        self.commit()
        self.blocked("review")
        self.base = self.git("rev-parse", "HEAD")
        self.put(SUITE, "#!/bin/sh\nexit 0\n")
        self.commit()
        self.blocked("review")

    def test_editorial_notes_add_pending_bullets_without_changing_other_bytes(
        self,
    ) -> None:
        self.put(CARD, (self.root / CARD).read_text().replace("1.0.1", "1.0.0"))
        self.put(
            OLD,
            f"## Highlights\n- {FIRST}\n* {EXTRA}\n- {EXTRA}\n\n## Details\n- Older private detail.\n",
        )
        self.base = self.commit()
        authored = (
            "# Lantern 1.0.2\n\nChanges since v1.0.0\n\n## Highlights\n\n"
            f"* {FEATURE}\n- {FIRST}\n- Reopen a collection from the home view.\n"
            "- Pin frequently used views to the sidebar.\n"
        )
        tail = (
            "\n## Upgrade\n\nRun `lantern update`.\n\n## Details\n\n"
            "### Limits\n\nSaved searches are local to this device."
        )
        draft = self.root / "release draft.md"
        draft.write_bytes((authored + tail).replace("\n", "\r\n").encode())
        original = draft.read_bytes()
        result = self.run_cli("--notes-file", draft.name, highlight=None)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"only the first 3", result.stderr)
        self.assertIn(b"bump release notes pass", result.stderr)
        self.git(
            "-c",
            "core.whitespace=cr-at-eol",
            "apply",
            "--index",
            "-",
            data=result.stdout,
        )
        expected = (authored + f"- {EXTRA}\n" + tail).replace("\n", "\r\n").encode()
        self.assertEqual((self.root / NEW).read_bytes(), expected)
        self.assertEqual(draft.read_bytes(), original)

    def test_editorial_notes_without_pending_bullets_are_copied_verbatim(self) -> None:
        authored = f"## Highlights\n- {FEATURE}\n\n## Details\n\n```sh\necho hello\n```"
        self.put("notes.md", authored)
        result = self.run_cli("--notes-file", "notes.md", highlight=None)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertNotIn(b"only the first 3", result.stderr)
        self.git("apply", "--index", "-", data=result.stdout)
        self.assertEqual((self.root / NEW).read_bytes(), authored.encode())

    def test_highlights_after_alternate_html_comment_end_are_visible(self) -> None:
        self.put("notes.md", f"<!-- Draft --!>\n## Highlights\n- {FEATURE}\n")
        result = self.run_cli("--notes-file", "notes.md", highlight=None)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(FEATURE.encode(), result.stdout)

    def test_bad_editorial_input_never_exposes_candidate(self) -> None:
        dest = self.root / "out"
        dest.mkdir(mode=0o700)
        draft = "notes.md"
        valid = f"## Highlights\n- {FEATURE}\n"
        for body, reason in (
            ("", "one ## Highlights"),
            (valid + "\n" + valid, "one ## Highlights"),
            (f"##Highlights\n- {FEATURE}\n", "one ## Highlights"),
            ("## Highlights preview\n- " + FEATURE + "\n", "one ## Highlights"),
            ("```markdown\n" + valid + "```\n", "one ## Highlights"),
            ("<!--\n" + valid + "-->\n", "one ## Highlights"),
            ("Draft follows <!--\n" + valid + "## Details\n-->\n", "one ## Highlights"),
            (
                "<!-- closed --> <!--\n" + valid + "## Details\n-->\n",
                "one ## Highlights",
            ),
            ("## Highlights\n\n## Details\n- Not a Highlight\n", "empty Highlights"),
            (valid + "  continued here\n", "single-line bullet"),
            ("## Highlights\n- feat: developer subject\n", "raw commit subject"),
            ("## Highlights\n- " + "😀" * 91 + "\n", "UTF-16 units"),
            (valid + "\n## Details\n\nChanges since v1.0.2\n", "members do not have"),
        ):
            with self.subTest(body=body):
                self.put(draft, body)
                result = self.run_cli(
                    "--notes-file", draft, highlight=None, output="out"
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")
                self.assertIn(reason, result.stderr.decode())
                self.assertEqual(list(dest.iterdir()), [])
        result = self.run_cli("--notes-file", draft, output="out")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"not allowed with argument", result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(list(dest.iterdir()), [])

    def test_excess_highlights_and_missing_history(self) -> None:
        self.put(CARD, (self.root / CARD).read_text().replace("1.0.1", "1.0.0"))
        self.put(
            OLD,
            f"## Highlights\n- {FIRST}\n- {EXTRA}\n- Switch between views with a click.\n",
        )
        self.base = self.commit()
        self.blocked("three Highlights")
        (self.root / OLD).rename(self.root / "earlier")
        self.base = self.commit()
        self.blocked("missing previous")

    def test_suite_sees_committed_candidate_and_pinned_parent(self) -> None:
        self.put(
            SUITE,
            """#!/bin/sh
set -eu
git diff --quiet HEAD
git diff --cached --quiet HEAD
test "$(git rev-parse HEAD^)" = "$BASE_SHA"
git show HEAD:plugins/lantern/VERSION | grep -Fx 1.0.2
""",
        )
        self.base = self.commit()
        self.apply()

    def test_missing_notes_check_is_not_a_pass(self) -> None:
        self.put("release/scripts/plugin-ci.sh", "#!/bin/sh\nexit 0\n")
        self.base = self.commit()
        self.blocked("skipped release notes")

    def test_unreviewed_manifest_behavior_and_removed_listing(self) -> None:
        self.put(MANIFEST, META.replace("{", '{"skills":"./other",'))
        self.commit()
        self.blocked("review")
        self.put(MANIFEST, META)
        self.put(CARD, '{"plugins":[]}')
        self.commit()
        self.blocked("marketplace")

    def test_append_with_newline_after_unterminated_bullet(self) -> None:
        self.put(CARD, (self.root / CARD).read_text().replace("1.0.1", "1.0.0"))
        prior = "## Highlights\n- " + FIRST
        self.put(OLD, prior)
        self.base = self.commit()
        self.put(OLD, prior + " edit to the original sentence\n")
        self.commit()
        self.blocked("review")
        self.put(OLD, prior + "\n- " + EXTRA + "\n")
        self.commit()
        self.apply()
        self.assertEqual(
            (self.root / NEW).read_text(),
            f"## Highlights\n- {FEATURE}\n- {FIRST}\n- {EXTRA}\n",
        )

    def test_carry_heading_with_trailing_space(self) -> None:
        self.put(CARD, (self.root / CARD).read_text().replace("1.0.1", "1.0.0"))
        self.put(OLD, f"## Highlights \n- {FIRST}\n")
        self.base = self.commit()
        self.apply()
        self.assertIn(FIRST, (self.root / NEW).read_text())

    def test_does_not_read_shell_startup_file(self) -> None:
        self.put("startup", "exit 42\n")
        self.env["BASH_ENV"] = str(self.root / "startup")
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(FEATURE.encode(), result.stdout)

    def test_no_lazy_fetch_in_partial_clone(self) -> None:
        self.git("config", "--local", "uploadpack.allowFilter", "true")
        self.put(VERSION, "1.0.3\n")
        self.commit()
        self.git(
            "clone",
            "-q",
            "--template=",
            "--filter=blob:none",
            "--no-checkout",
            self.root.as_uri(),
            "client",
        )
        self.root /= "client"
        missing = ("rev-list", "--objects", "--missing=print", "HEAD")
        before = self.git(*missing)
        self.assertIn("?", before)
        self.blocked("no candidate")
        self.assertEqual(self.git(*missing), before)

    def test_transformed_notes_are_not_the_checked_bytes(self) -> None:
        self.put(".gitattributes", "v1.0.2.md text working-tree-encoding=UTF-16LE\n")
        self.base = self.commit()
        self.blocked("bytes")

    def test_suite_failure_and_candidate_drift(self) -> None:
        self.put(SUITE, "#!/bin/sh\nexit 42\n")
        self.base = self.commit()
        self.blocked("tests/ci.sh failed")
        self.put(SUITE, '#!/bin/sh\nprintf "wrong\\n" >VERSION\n')
        self.base = self.commit()
        self.blocked("changed")

    def test_late_tag_or_head_move(self) -> None:
        # The fixture suite is a second local writer, after the notes check ran.
        self.put(SUITE, f'#!/bin/sh\ngit -C "{self.root}" tag lantern--v1.0.2\n')
        self.base = self.commit()
        self.blocked("tag")
        self.put(
            SUITE,
            f'#!/bin/sh\ngit -C "{self.root}" -c user.name=Peer -c user.email=peer@example.invalid commit --allow-empty -qm peer\n',
        )
        self.base = self.commit()
        self.blocked("HEAD", version="1.0.3")
        self.assertNotEqual(self.git("rev-parse", "HEAD"), self.base)


if __name__ == "__main__":
    unittest.main()
