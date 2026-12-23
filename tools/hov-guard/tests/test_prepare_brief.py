"""Exercise the brief CLI with disposable repositories and real Git objects."""

import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "prepare_brief.py"
TASK = b"Preserve the lighthouse bearing.\n"
SOURCE = "raise RuntimeError('never import me')\n\n@station\nasync def lighthouse_bearing():\n    return 'north'\n"


class BriefTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "out"
        self.out.mkdir(0o700)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q", "--template=", "-b", "topic")
        (self.root / "src").mkdir()
        self.module = self.root / "src/chart.py"
        self.module.write_text(SOURCE)
        (self.root / "src/other.py").write_text("def snow(): return 'winter'\n")
        (self.root / "outside.py").write_text("def lighthouse(): return 'outside'\n")
        self.base = self.commit()

    def git(self, *args: str) -> str:
        return (
            subprocess.check_output(["git", *args], cwd=self.root, env=self.env)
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

    def invoke(
        self, *paths: str, task: bytes = TASK, base: str | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [
                sys.executable,
                "-IB",
                SCRIPT,
                "--base",
                base if base is not None else self.base,
                "--output-dir",
                self.out,
                *(paths or ("src",)),
            ],
            cwd=self.root,
            env=self.env,
            input=task,
            capture_output=True,
            timeout=10,
            check=False,
        )

    def saved(self, result: subprocess.CompletedProcess[bytes]) -> Path:
        self.assertEqual(result.returncode, 0, result.stderr)
        path = Path(result.stdout.decode().removesuffix("\n"))
        self.assertEqual(path.parent, self.out)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        return path

    def refused(self, result: subprocess.CompletedProcess[bytes]) -> None:
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"Traceback", result.stderr)
        self.assertIn(b"no brief", result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(list(self.out.iterdir()), [])

    def test_only_matching_committed_definitions_with_line_numbers(self) -> None:
        self.module.write_text("def lighthouse(): return 'later'\n")
        newer = self.commit()
        self.git("replace", self.base, newer)
        self.module.write_text("def lighthouse(): return 'dirty'\n")
        self.env["GIT_DIR"] = str(self.root / "missing")
        before = self.git_status_without_override()
        text = self.saved(self.invoke()).read_text()
        self.assertTrue(text.startswith(TASK.decode()))
        self.assertIn(self.base, text)
        self.assertIn("src/chart.py:3", text)
        self.assertIn(
            "@station\nasync def lighthouse_bearing():\n    return 'north'", text
        )
        for excluded in ("outside", "snow", "later", "dirty", "never import me"):
            self.assertNotIn(excluded, text)
        self.assertEqual(before, self.git_status_without_override())

    def git_status_without_override(self) -> str:
        return subprocess.check_output(
            ["git", "status", "--porcelain", "-uno"],
            cwd=self.root,
            env={k: v for k, v in self.env.items() if k != "GIT_DIR"},
        ).decode()

    def test_ranks_names_and_deduplicates_overlapping_roots(self) -> None:
        (self.root / "src/also.py").write_text("def weather(): return 'bearing'\n")
        self.base = self.commit()
        first = self.saved(self.invoke("src", "src/chart.py")).read_bytes()
        second = self.saved(self.invoke("src/also.py", "src/chart.py")).read_bytes()
        self.assertEqual(first, second)
        self.assertEqual(first, self.saved(self.invoke("src")).read_bytes())
        self.assertEqual(first.count(b"@station"), 1)
        self.assertLess(first.index(b"@station"), first.index(b"def weather"))

    def test_class_words_match_but_a_directory_alone_is_not_relevance(self) -> None:
        self.module.write_text("class LighthouseBearing: pass\n")
        self.base = self.commit()
        text = self.saved(self.invoke(task=b"src lighthouse bearing")).read_text()
        self.assertIn("class LighthouseBearing", text)
        self.assertNotIn("def snow", text)
        self.assertIn(
            "No matching", self.saved(self.invoke(task=b"fix chart module")).read_text()
        )

    def test_long_lines_keep_the_match_and_fit_the_byte_budget(self) -> None:
        self.module.write_text(
            "def lighthouse():\n"
            + ("    # bearing " + "x" * 300 + "\n") * 60
            + "    pass\n"
        )
        self.base = self.commit()
        result = self.saved(self.invoke()).read_bytes()
        self.assertIn(b"def lighthouse", result)
        self.assertLessEqual(len(result) - len(TASK), 16000)

    def test_source_labels_inside_strings_stay_inside_the_fence(self) -> None:
        source = 'def lighthouse():\n    return """\n```\n--- other.py:1 ---\n"""\n'
        self.module.write_bytes(source.replace("\n", "\r\n").encode())
        self.base = self.commit()
        for flags in ((), ("--whole-if-fits",)):
            text = self.saved(
                self.invoke(*flags, "src/chart.py", task=b"lighthouse")
            ).read_text()
            self.assertTrue(text.startswith("lighthouse\n\nPython"))
            self.assertIn("````python\n" + source + "````\n", text)

    def test_literal_path_not_glob(self) -> None:
        (self.root / "src/[ab].py").write_text("class Lighthouse: pass\n")
        (self.root / "src/a.py").write_text("class Lighthouse: wrong = True\n")
        self.base = self.commit()
        text = self.saved(self.invoke("src/[ab].py")).read_text()
        self.assertIn("class Lighthouse: pass", text)
        self.assertNotIn("wrong", text)

    def test_large_definition_includes_matched_line_and_bounds_added_utf8_bytes(
        self,
    ) -> None:
        lines = ["class Navigation:\n"] + ["    # " + "🌊" * 30 + "\n"] * 190
        lines.append("    lighthouse = 'dock'\n")
        self.module.write_text(
            "".join(lines)
            + "\n"
            + "\n".join(
                f"def lighthouse_{i}(): return '{'🌊' * 20}'" for i in range(190)
            )
        )
        self.base = self.commit()
        task = b"Navigation lighthouse dock"
        payload = self.saved(self.invoke(task=task)).read_bytes()
        self.assertIn("lighthouse = 'dock'", payload.decode())
        self.assertLessEqual(len(payload) - len(task), 16000)

    def test_no_match_does_not_pad_with_irrelevant_code(self) -> None:
        text = self.saved(self.invoke(task=b"Oranges")).read_text()
        self.assertIn("Oranges", text)
        self.assertIn("No matching", text)
        self.assertNotIn("def ", text)

    def test_missing_unsafe_or_non_python_scope_is_not_partial_success(self) -> None:
        (self.root / "linked.py").symlink_to("outside.py")
        (self.root / "broken.py").write_text("def broken(:\n")
        self.base = self.commit()
        for bad in (
            "absent",
            "../src",
            "/src",
            ":(glob)*",
            "linked.py",
            "broken.py",
            "src/*.py",
            "",
        ):
            with self.subTest(bad=bad):
                self.refused(self.invoke("src", bad))

    def test_no_binary_or_oversized_source_in_whole_file_mode(self) -> None:
        for raw in (b"# nothing\x00", b"#" * (8 * 1024**2 + 1)):
            with self.subTest(size=len(raw)):
                self.module.write_bytes(raw)
                self.base = self.commit()
                self.refused(self.invoke("--whole-if-fits", "src/chart.py"))

    def test_rejects_unpinned_input_and_unusable_task(self) -> None:
        for base in ("HEAD", self.base[:12], self.git("rev-parse", "HEAD^{tree}")):
            self.refused(self.invoke(base=base))
        for task in (b" \n", b"\x00text", b"\xff"):
            self.refused(self.invoke(task=task))

    def test_parallel_workers_get_separate_files(self) -> None:
        tasks = [TASK + f"worker {n}".encode() for n in range(6)] + [TASK, TASK]
        with ThreadPoolExecutor(8) as pool:
            paths = [
                self.saved(r)
                for r in pool.map(lambda task: self.invoke(task=task), tasks)
            ]
        self.assertEqual(len(set(paths)), len(tasks))
        self.assertEqual(set(self.out.iterdir()), set(paths))
        for path, task in zip(paths, tasks, strict=True):
            self.assertTrue(path.read_bytes().startswith(task))

    def test_explicit_small_files_include_their_imports_and_constants_only_on_request(
        self,
    ) -> None:
        self.module.write_text(
            "from other import snow\nBEARING = 42\n\ndef lighthouse(): return BEARING\n"
        )
        self.base = self.commit()
        paths = ("src/chart.py", "src/other.py")
        excerpts = self.saved(self.invoke(*paths)).read_text()
        self.assertNotIn("BEARING = 42", excerpts)
        self.assertNotIn("def snow", excerpts)
        whole = self.saved(self.invoke("--whole-if-fits", *paths)).read_text()
        self.assertIn("src/chart.py:1", whole)
        self.assertIn(self.module.read_text(), whole)
        self.assertIn("def snow", whole)
        self.assertNotIn("outside", whole)
        self.assertLessEqual(len(whole.encode()) - len(TASK), 16000)

    def test_whole_file_request_cannot_expand_a_directory_or_exceed_budget(
        self,
    ) -> None:
        self.refused(self.invoke("--whole-if-fits", "src"))
        self.module.write_text("#" + "🌊" * 5000 + "\n" + SOURCE)
        self.base = self.commit()
        ranked = self.saved(self.invoke("src/chart.py")).read_bytes()
        fallback = self.saved(
            self.invoke("--whole-if-fits", "src/chart.py")
        ).read_bytes()
        self.assertEqual(fallback, ranked)
        self.assertIn(b"lighthouse_bearing", fallback)
        self.assertLessEqual(len(fallback) - len(TASK), 16000)

    def test_non_private_directory_and_alias_are_rejected(self) -> None:
        self.out.chmod(0o755)
        self.refused(self.invoke())
        self.out.chmod(0o700)
        link = self.root / "alias"
        link.symlink_to(self.out)
        self.out = link
        self.refused(self.invoke())


if __name__ == "__main__":
    unittest.main()
