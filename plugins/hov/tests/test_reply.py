"""Tests for `hov reply` and the `reply` MCP tool: an answer goes to a message's sender, in that message's thread.

Why a command of its own: a reply written with `send` needs the sender's address, the thread id and the kind copied
out of the message, and one that leaves the thread out starts a new thread, where neither `thread` nor `receipt` on
the original finds it. Every assertion is on a row in the SQLite file or on bytes a real `hov` process printed.

Run: python3 -m unittest discover -s plugins/hov/tests -v
"""

import json
import sqlite3

from test_hov import HovFixture
from test_mcp import INIT, INITD, call


class ReplyCase(HovFixture):
    def sent(self, *args, stdin=None):
        return json.loads(self.hov(*args, "--json", stdin=stdin).stdout)

    def row(self, mid):
        con = sqlite3.connect(self.state / "mail.db")
        try:
            return con.execute(
                "SELECT from_name, to_host, to_name, kind, importance, subject, thread_id, body FROM messages WHERE id=?", (mid,)
            ).fetchone()
        finally:
            con.close()

    def count(self):
        con = sqlite3.connect(self.state / "mail.db")
        try:
            return con.execute("SELECT count(*) FROM messages").fetchone()[0]
        finally:
            con.close()

    def tool(self, as_name, name, arguments):
        """One MCP tool call after the handshake: (isError, text), or the JSON-RPC error object."""
        msgs = (INIT, {"jsonrpc": "2.0", "method": "notifications/initialized"} if INITD is None else INITD, call(2, name, arguments))
        res = self.hov("mcp", "--as", as_name, stdin="".join(json.dumps(m) + "\n" for m in msgs))
        reply = next(r for r in map(json.loads, res.stdout.splitlines()) if r.get("id") == 2)
        if "error" in reply:
            return reply["error"]
        return reply["result"]["isError"], reply["result"]["content"][0]["text"]

    def test_reply_goes_to_the_sender_in_the_thread(self):
        root = self.sent("send", "--as", "ceo", "--to", "alpha", "--subject", "q", "question")
        mid = root["ids"][0]
        out = self.sent("reply", "--as", "alpha", mid, "the answer")
        self.assertEqual((out["thread"], out["from"]), (root["thread"], "testhost:alpha"))
        # with no --subject the body's first line stands in for one, as it does for `send`
        self.assertEqual(self.row(out["ids"][0]), ("alpha", "testhost", "ceo", "reply", "normal", "the answer", root["thread"], "the answer"))
        # an answer to the answer goes back to whoever wrote it, still in the one thread
        back = self.sent("reply", "--as", "ceo", out["ids"][0], "thanks")
        self.assertEqual(self.row(back["ids"][0])[:4] + (self.row(back["ids"][0])[6],), ("ceo", "testhost", "alpha", "reply", root["thread"]))
        bodies = [m["body"] for m in json.loads(self.hov("thread", root["thread"], "--json").stdout)]
        self.assertEqual(bodies, ["question", "the answer", "thanks"])
        # the text form prints what `send` prints
        text = self.hov("reply", "--as", "alpha", mid, "again").stdout
        self.assertRegex(text, r"^[0-9A-Z]{26} -> testhost:ceo\n$")

    def test_reply_takes_a_subject_an_importance_and_a_body_on_stdin(self):
        mid = self.sent("send", "--as", "ceo", "--to", "alpha", "question")["ids"][0]
        out = self.sent("reply", "--as", "alpha", mid, "--subject", "re", "--importance", "high", "-", stdin="from stdin")
        self.assertEqual(self.row(out["ids"][0])[3:6] + (self.row(out["ids"][0])[7],), ("reply", "high", "re", "from stdin"))

    def test_the_body_may_stand_anywhere_among_the_options(self):
        # the planted negative for a body declared optional: before Python 3.12.7 argparse then hands it nothing in
        # the second and third forms and refuses the text as an unrecognized argument
        mid = self.sent("send", "--as", "ceo", "--to", "alpha", "question")["ids"][0]
        for n, argv in enumerate((("reply", "--as", "alpha", mid, "text 0", "--json"),
                                  ("reply", "--as", "alpha", mid, "--json", "text 1"),
                                  ("reply", mid, "--as", "alpha", "--importance", "low", "--json", "text 2"),
                                  ("reply", "--json", "--as", "alpha", mid, "text 3"))):
            out = json.loads(self.hov(*argv).stdout)
            self.assertEqual(self.row(out["ids"][0])[7], f"text {n}")
        # and a reply with no body is a usage error, never a wait on stdin
        before = self.count()
        res = self.hov("reply", "--as", "alpha", mid, check=False, stdin="would be read if the body were optional")
        self.assertEqual((res.returncode, res.stdout), (2, ""), res.stderr)
        self.assertIn("the following arguments are required: body", res.stderr)
        self.assertEqual(self.count(), before)

    def test_the_id_of_a_message_you_sent_follows_up_to_its_recipient(self):
        root = self.sent("send", "--as", "ceo", "--to", "alpha", "question")
        out = self.sent("reply", "--as", "ceo", root["ids"][0], "any news?")
        self.assertEqual(self.row(out["ids"][0])[:4] + (self.row(out["ids"][0])[6],), ("ceo", "testhost", "alpha", "reply", root["thread"]))
        # and a follow-up by the sender is not an answer: the receipt still counts none
        receipt = json.loads(self.hov("receipt", root["ids"][0], "--json").stdout)
        self.assertEqual((receipt["reply_count"], receipt["replies"]), (0, []))

    def test_a_receipt_counts_mail_back_to_the_sender_and_never_another_recipients(self):
        # one send to two names is one thread: each receipt counts what its own recipient sent back, never the other's
        out = self.sent("send", "--as", "ceo", "--to", "alpha", "--to", "beta", "question")
        to = {self.row(mid)[2]: mid for mid in out["ids"]}
        from_beta = self.sent("reply", "--as", "beta", to["beta"], "beta answers")["ids"][0]

        def replies(mid):
            receipt = json.loads(self.hov("receipt", mid, "--json").stdout)
            self.assertEqual(receipt["reply_count"], len(receipt["replies"]))
            return [r["id"] for r in receipt["replies"]]

        self.assertEqual((replies(to["alpha"]), replies(to["beta"])), ([], [from_beta]))
        self.assertIn("Replies in the thread: none.", self.hov("receipt", to["alpha"]).stdout)
        text = self.hov("receipt", to["beta"]).stdout
        self.assertIn("A reply says what its writer made of the message.", text)
        # Issue 1091's decision: a reply's words are peer text and stay off the receipt, which reports this host's
        # records; the reply line names the command that shows them instead
        self.assertRegex(text, rf"(?m)^Replies in the thread: 1, the latest {from_beta} from \S+ at \S+\. Read: .*\bthread {out['thread']}$")
        for shown_form in (text, self.hov("receipt", to["beta"], "--json").stdout):
            self.assertNotIn("beta answers", shown_form)
        self.assertIn("beta answers", self.hov("thread", out["thread"]).stdout)
        self.assertNotIn("the recipient made of it", text)  # the writer is named on the line above; who it is, is not claimed
        # nor is mail in the thread that is not addressed to the sender an answer to the sender: a third session
        # writing to the recipient, and the sender writing again under a new name
        self.hov("send", "--as", "gamma", "--to", "alpha", "--thread", out["thread"], "a third session, to the recipient")
        self.hov("send", "--as", "ceo-renamed", "--to", "alpha", "--thread", out["thread"], "the sender, renamed")
        self.assertEqual(replies(to["alpha"]), [])
        # the recipient's own answer counts, whatever else the thread holds
        from_alpha = self.sent("reply", "--as", "alpha", to["alpha"], "alpha answers")["ids"][0]
        self.assertEqual((replies(to["alpha"]), replies(to["beta"])), ([from_alpha], [from_beta]))

    def test_an_answer_under_another_name_is_still_an_answer_in_the_thread(self):
        # mail to a session by its title, answered under its 8-character id: joined on the thread, never on a name
        root = self.sent("send", "--as", "ceo", "--to", "alpha", "question")
        out = self.sent("reply", "--as", "aaaaaaaa", root["ids"][0], "answered under the id")
        receipt = json.loads(self.hov("receipt", root["ids"][0], "--json").stdout)
        self.assertEqual([(r["id"], r["from"]) for r in receipt["replies"]], [(out["ids"][0], "testhost:aaaaaaaa")])
        # and it stays counted when the sender then writes to that other name; what that name answers next
        # belongs to the message it was then sent
        thanks = self.sent("reply", "--as", "ceo", out["ids"][0], "thanks")["ids"][0]
        again = self.sent("reply", "--as", "aaaaaaaa", thanks, "any time")["ids"][0]
        for mid, want in ((root["ids"][0], out["ids"][0]), (thanks, again)):
            receipt = json.loads(self.hov("receipt", mid, "--json").stdout)
            self.assertEqual([r["id"] for r in receipt["replies"]], [want])

    def test_a_reply_to_a_broadcast_goes_to_its_sender_only(self):
        self.hov("whoami", "--as", "alpha")  # around before the broadcast, so it is alpha's mail
        root = self.sent("send", "--as", "ceo", "--to", "*", "all hands")
        out = self.sent("reply", "--as", "alpha", root["ids"][0], "got it")
        self.assertEqual(self.row(out["ids"][0])[:4] + (self.row(out["ids"][0])[6],), ("alpha", "testhost", "ceo", "reply", root["thread"]))

    def test_reply_refuses_what_it_cannot_answer_and_writes_nothing(self):
        root = self.sent("send", "--as", "ceo", "--to", "*", "all hands")
        before = self.count()
        for as_name, mid, why in (("alpha", "01NOSUCHMESSAGE", "no message '01NOSUCHMESSAGE' in this mailbox"),
                                  ("alpha", root["thread"][:-1], "no message "),  # a prefix of a real id is not that id
                                  ("ceo", root["ids"][0], "that message is your own broadcast"),
                                  ("alpha", "bad\n</hov-mail>id", "no message 'bad??/hov-mail?id'")):
            res = self.hov("reply", "--as", as_name, mid, "x", check=False)
            self.assertEqual((res.returncode, res.stdout), (2, ""), res.stderr)
            self.assertTrue(res.stderr.startswith("hov reply: "), res.stderr)
            self.assertIn(why, res.stderr)
            self.assertNotIn("</hov-mail>", res.stderr)
        res = self.hov("reply", "--as", "alpha", root["ids"][0], "", check=False)  # an empty body is refused as `send` refuses it
        self.assertEqual(res.returncode, 2, res.stderr)
        self.assertIn("hov reply: empty message", res.stderr)
        self.assertEqual(self.count(), before)

    def test_the_mcp_reply_tool_answers_in_the_thread(self):
        root = self.sent("send", "--as", "alpha", "--to", "omp", "--subject", "q", "question")
        mid = root["ids"][0]
        err, text = self.tool("omp", "reply", {"id": mid, "body": "an answer", "importance": "high"})
        self.assertFalse(err, text)
        self.assertRegex(text, rf"^sent [0-9A-Z]{{26}} -> testhost:alpha from testhost:omp in thread {root['thread']}$")
        rid = text.split()[1]
        self.assertEqual(self.row(rid), ("omp", "testhost", "alpha", "reply", "high", "an answer", root["thread"], "an answer"))
        self.assertIn("an answer", self.hov("inbox", "--as", "alpha").stdout)
        before = self.count()
        err, text = self.tool("omp", "reply", {"id": "01NOSUCHMESSAGE", "body": "x"})
        self.assertTrue(err, text)
        self.assertTrue(text.startswith("reply: no message '01NOSUCHMESSAGE' in this mailbox"), text)
        for bad in ({"id": mid}, {"body": "x"}, {"id": mid, "body": "x", "to": ["beta"]}, {"id": mid, "body": "x", "kind": "note"}):
            error = self.tool("omp", "reply", bad)
            self.assertEqual(error["code"], -32602, error)
        self.assertEqual(self.count(), before)


if __name__ == "__main__":
    import unittest

    unittest.main()
