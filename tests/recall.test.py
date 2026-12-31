#!/usr/bin/env python3
"""bin/recall.py: finds what a compaction dropped, in this session only, and never prints a key."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

RECALL = Path(os.environ.get("RECALL_UNDER_TEST") or Path(__file__).resolve().parents[1] / "bin" / "recall.py")
SID = "11111111-2222-3333-4444-555555555555"


def user(text, **kw):
    return {"type": "user", "timestamp": "2026-12-01T10:00:00Z", "message": {"content": text}, **kw}


def call(id_, command):
    return {"type": "assistant", "timestamp": "2026-12-01T10:01:00Z",
            "message": {"content": [{"type": "tool_use", "id": id_, "name": "Bash", "input": {"command": command}}]}}


def result(id_, text):
    return {"type": "user", "timestamp": "2026-12-01T10:02:00Z",
            "message": {"content": [{"type": "tool_result", "tool_use_id": id_, "content": text}]}}


class Recall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def write(self, records, sid=SID, project="-a-b"):
        d = self.home / ".claude" / "projects" / project
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.jsonl").write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in records))

    def recall(self, *args, sid=SID, program=RECALL, env=None):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "CLAUDE_CODE_SESSION_ID": sid, **(env or {})}
        return subprocess.run([sys.executable, "-IB", str(program), *args], check=False, capture_output=True, text=True, env=env, timeout=30)

    def test_the_dropped_detail_outranks_the_summary_that_mentions_it(self):
        self.write([call("a", "python3 /tmp/x9/timing.py --out /tmp/x9/r.json"),
                    user("Summary: ran the timing script", isCompactSummary=True)])
        first = self.recall("timing", "script", "tmp").stdout.splitlines()[0]
        self.assertIn("/tmp/x9/timing.py", first)
        self.assertIn("tool call, line 1", first)

    def test_an_earlier_lookup_never_outranks_the_record(self):
        # The lookup used another word, so its call holds none of this search's words.
        self.write([result("r", "export folder is /srv/out42"), call("b", "recall folder"),
                    result("b", "[2026 result, line 1] export folder is /srv/out42 export export")])
        self.assertTrue(self.recall("export").stdout.startswith("[2026-12-01T10:02 result, line 1]"))

    def test_a_lookup_does_not_find_itself(self):
        self.write([user("our plan is alpha"), call("b", "cd /x && recall zzqq"), call("c", "python3 -B bin/recall.py -n 3 zzqq")])
        self.assertIn("nothing in this transcript", self.recall("zzqq").stdout)
        for run in ("timeout 30 recall zzqq", "X=1 recall zzqq", '"/opt/a b@c/plugins/recall/bin/recall" -s zzqq', '"$HOME/.local/bin/recall" zzqq', "recall 'zzqq (a|b)' 2>&1 | head -20", "recall zzqq\n"):
            self.write([call("d", run)])
            self.assertIn("nothing in this transcript", self.recall("zzqq").stdout, run)

    def test_a_lookup_the_user_ran_is_a_copy_too(self):
        # A summary weighs what a message in the user's place weighs, so only the mark on a copy, or its absence, sets the order.
        told = user("Summary: export folder is /srv/out42", isCompactSummary=True)
        self.write([told, user("<local-command-caveat>export, says Claude Code</local-command-caveat>", isMeta=True),
                    user("<bash-input>recall export</bash-input>"), user("<bash-stdout>[2026 result, line 1] export export</bash-stdout>")])
        self.assertEqual([x.split("line ")[1][0] for x in self.recall("-s", "export").stdout.splitlines()], ["1", "4"])
        self.write([told, user("<bash-input>recall other</bash-input>"), user("<bash-stdout>nothing</bash-stdout>"),
                    user("<bash-input>cat notes</bash-input>"), user("<bash-stdout>export goes to /srv/new</bash-stdout>")])
        self.assertEqual([x.split("line ")[1][0] for x in self.recall("export").stdout.splitlines()], ["5", "1"])

    def test_a_command_that_only_mentions_recall_is_still_found(self):
        for command in ("grep -r recall zzqq/", 'git commit -m "fix: zzqq folder\nrecall now masks"', "cat > n.md <<'E'\nrecall zzqq\nE\nmv n.md /srv/zzqq",
                        'grep -rn "x\\|recall zzqq" src', 'gh issue create --body "zzqq (recall it later)"', "recall zzqq; rm -r /srv/zzqq"):
            self.write([call("d", command)])
            self.assertIn("tool call, line 1]", self.recall("zzqq").stdout, command)

    def test_user_only_is_what_the_user_typed(self):
        agent = {"origin": {"kind": "task-notification"}}
        self.write([
            user("never email"), user("never email, typed", origin={"kind": "human"}, promptSource="typed"),
            user("never email, from a hook", isMeta=True), user("never email, says an agent", **agent),
            user("<task-notification>never email</task-notification>"), user("never email, by a script", promptSource="sdk"),
            result("r", "never email appears in this file"),
            {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": "never email, sent midway"}},
            {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": "never email, agent", **agent}},
        ])
        out = self.recall("-u", "-n", "20", "never email").stdout
        self.assertEqual(sorted(int(x.split("]")[0]) for x in out.split("line ")[1:]), [1, 2, 8], out)
        self.assertIn("note, line 4]", self.recall("-n", "20", "never email").stdout)

    def test_a_typed_command_and_pasted_markup_are_the_users_words(self):
        tag = "<command-name>/goal</command-name><command-args>{}</command-args>"
        self.write([user(tag.format("never email")), user(tag.format("") + " never email"), user("<div>never email</div>"),
                    user("<div>never email</div> pasted", origin={"kind": "human"}), user(tag.format("never email, a skill"), isMeta=True),
                    user("<local-command-stdout>" + tag.format("never email") + "</local-command-stdout>")])
        out = self.recall("-u", "-n", "20", "never email").stdout
        self.assertEqual(sorted(int(x.split("]")[0]) for x in out.split("line ")[1:]), [1, 4], out)

    def test_another_session_in_the_same_folder_is_never_searched(self):
        self.write([user("our plan is alpha")])
        self.write([user("their plan is omega")], sid="99999999-2222-3333-4444-555555555555")
        self.assertIn("nothing in this transcript", self.recall("omega").stdout)
        for sid in ("", "../../x", "00000000-0000-0000-0000-000000000000"):
            r = self.recall("omega", sid=sid)
            self.assertEqual((r.returncode, r.stdout), (2, ""), sid)

    def test_a_session_forked_after_a_compaction_still_finds_what_was_dropped(self):
        def said(text, minute, **kw):
            return {**user(text, **kw), "timestamp": f"2026-12-01T10:{minute}:00.000Z"}
        folder = self.home / ".claude" / "projects" / "-a-b"
        parent, middle, stranger = (c * 8 + "-2222-3333-4444-555555555555" for c in "789")
        summary = f"They asked why it says read the full transcript at: /x/-a-b/{stranger}.jsonl. We made a plan.\n" \
                  "If you need specific details, read the full transcript at: {}\nContinue."
        # The parent has since moved to another worktree, so the path in its summary is stale.
        first = said(summary.format(f"/home/x/.claude/projects/-old/{parent}.jsonl"), 20, isCompactSummary=True, uuid="aaaaaaaa-1")
        second = said(summary.format(folder / f"{middle}.jsonl"), 40, isCompactSummary=True, uuid="aaaaaaaa-2")
        self.write([said("zebra lives in /srv/dropped", 10), first, said("zebra moved, in the parent, after the fork", 30)], sid=parent, project="-c-d")
        self.write([first, said("zebra eats at /srv/middle", 35), second, said("zebra later, in the middle one", 50)], sid=middle)
        self.write([said("zebra belongs to a stranger", 10)], sid=stranger)
        self.write([second, said("zebra now", 45)])
        out = self.recall("-n", "20", "zebra").stdout
        self.assertEqual([x.split("] ")[1] for x in out.splitlines()], ["zebra now", "zebra eats at /srv/middle", "zebra lives in /srv/dropped"])
        self.assertIn(f"line 1 of {parent}.jsonl]", out)
        # A summary can only point at a transcript of ours, and one that names its own file ends the search.
        outside = self.home / "x" / "y" / ("6" * 8 + "-2222-3333-4444-555555555555.jsonl")
        outside.parent.mkdir(parents=True)
        outside.write_text(json.dumps(said("zebra outside", 10)))
        for path in (outside, folder / "gone.jsonl", folder / f"{SID}.jsonl", folder / f"{stranger}.jsonl"):
            self.write([said(summary.format(path), 20, isCompactSummary=True, uuid="aaaaaaaa-3"), said("zebra now", 45)])
            self.assertEqual(self.recall("-n", "20", "zebra").stdout.count("zebra"), 1, path)

    def test_credentials_are_masked_whole_wherever_the_passage_is_cut(self):
        body = "a1B2" * 12
        pem = "-----BEGIN RSA " + "PRIVATE KEY-----\n" + ("a1B2" * 16 + "\n") * 30 + "-----END RSA " + "PRIVATE KEY-----"
        shapes = ["sk-ant-" + body, "sk-" + "proj-" + "a1B2" * 100, "gh" + "p_" + body, "xox" + "b-" + body, "AKIA" + "A1B2" * 4,
                  "sk_" + "live_" + body, "PASSWORD=" + body, "postgres://u:" + body + "@h/db", "Authorization: Bearer " + body, pem]
        for shape in shapes:
            for text in (f"zebra {shape} yak", f"{shape} zebra", f"zebra x\\n{shape}"):
                self.write([user(text)])
                for width in ("40", "60", "320", "5000"):
                    out = self.recall("-w", width, "zebra").stdout
                    self.assertIn("zebra", out, shape[:14])
                    self.assertNotRegex(out, "(?i)a1b2a1b2", shape[:14] + width)

    def test_a_credential_known_only_by_its_key_is_masked(self):
        value = "a1B2" * 8
        for fields in ({"api_key": value}, {"password": value}, {"headers": {"x-api-key": value}}, {"env": {"TOKEN": value, "AWS_SECRET_ACCESS_KEY": value}},
                       {"password": [value]}, {"env": [{"name": "API_TOKEN", "value": value}]}, {"env": [{"Name": "API_TOKEN", "Value": value}]},
                       {"password": {"value": value}}, {"password": {"text": value}}, {"token": [{"content": [{"text": value}]}]}):
            made = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a", "name": "X", "input": {"q": "zebra", **fields}}]}}
            for record in (made, result("a", [{"type": "text", "text": "zebra"}, fields])):
                self.write([record])
                out = self.recall("-w", "5000", "zebra").stdout
                self.assertIn("zebra", out)
                self.assertNotIn("a1B2", out, fields)

    def test_a_word_found_only_inside_a_credential_shows_nothing(self):
        self.write([user("token gh" + "p_" + "a1B2" * 9)])
        self.assertIn("nothing in this transcript", self.recall("a1b2a1b2").stdout)

    def test_nothing_is_shown_when_the_masking_rules_are_missing(self):
        lone = self.home / "bin" / "recall.py"
        lone.parent.mkdir()
        lone.write_text(RECALL.read_text())
        self.write([user("our plan is alpha")])
        r = self.recall("alpha", program=lone)
        self.assertEqual((r.returncode, r.stdout), (2, ""))
        self.assertIn("nothing is shown", r.stderr)

    def test_the_installed_symlink_finds_the_rules(self):
        link = self.home / "recall"
        link.symlink_to(RECALL)
        self.write([user("our plan is alpha")])
        self.assertIn("our plan is alpha", self.recall("alpha", program=link).stdout)

    def test_helpers_thinking_and_odd_records_are_skipped(self):
        self.write([user("zebra from a helper", isSidechain=True), {"type": "user", "message": "zebra"},
                    {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "zebra"}]}},
                    {"type": "attachment", "attachment": "zebra"}, "[1]", user("a zebra \ud800 stripe")])
        r = self.recall("zebra")
        self.assertEqual((r.returncode, r.stdout.count("line ")), (0, 1), r.stderr)
        self.assertIn("line 6]", r.stdout)

    def test_config_dir_and_repeats(self):
        self.write([user("our plan is alpha"), user("our plan is alpha")])
        (self.home / ".claude").rename(self.home / "elsewhere")
        out = self.recall("alpha", env={"CLAUDE_CONFIG_DIR": str(self.home / "elsewhere")}).stdout
        self.assertEqual(out.count("our plan is alpha"), 1)

    def test_half_written_last_line_and_other_letters(self):
        self.write([user("the café menu is in İstanbul/plan.md"), '{"type":"user","message":{"content":"café'])
        r = self.recall("café")
        self.assertEqual(r.returncode, 0)
        self.assertIn("İstanbul/plan.md", r.stdout)

    def test_a_large_transcript_is_quick(self):
        filler = json.dumps(result("f", "lorem ipsum dolor " * 3000))
        self.write([filler] * 1200 + [result("r", "needle lives in /opt/needle.cfg")] + [filler] * 50)
        t = time.monotonic()
        self.assertIn("/opt/needle.cfg", self.recall("needle").stdout)
        self.assertLess(time.monotonic() - t, 10)

    def test_a_large_command_is_quick(self):
        self.write([call("a", "a=1\n" * 40000 + "\n" * 40000 + "echo needle")])
        t = time.monotonic()
        self.assertIn("needle", self.recall("needle").stdout)
        self.assertLess(time.monotonic() - t, 5)


if __name__ == "__main__":
    unittest.main()
