"""Black-box tests of release preparation. Only disposable local repositories."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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

    def commit(self) -> str:
        self.git("add", "-A")
        self.git(
            "-c",
            "user.name=Example",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        return self.git("rev-parse", "HEAD")

    def run_cli(
        self, version: str = "1.0.2", highlight: str = FEATURE, plugin: str = "lantern"
    ) -> subprocess.CompletedProcess[bytes]:
        result = subprocess.run(
            [
                sys.executable,
                "-IB",
                str(SCRIPT),
                plugin,
                version,
                "--base",
                self.base,
                "--highlight",
                highlight,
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
