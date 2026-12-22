#!/usr/bin/env python3
"""Hermetic gsc tests: no credentials, Google client libraries or API traffic."""
from __future__ import annotations

import contextlib
import datetime as real_datetime
import importlib.util
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gsc_cli", ROOT / "bin/gsc.py")
gsc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gsc)

# Every subcommand with the arguments it requires, so each parses on its own.
SUBCOMMANDS = {
    "sites": ["sites"],
    "query": ["query", "--site", "example.com"],
    "pages": ["pages", "--site", "example.com"],
    "url": ["url", "--site", "example.com", "--url", "https://example.com/"],
    "sitemap list": ["sitemap", "list", "--site", "example.com"],
    "sitemap submit": [
        "sitemap", "submit", "--site", "example.com",
        "--url", "https://example.com/sitemap.xml",
    ],
}


def parse(argv):
    return gsc.build_parser().parse_args(argv)


class JsonFlagPosition(unittest.TestCase):
    """--json before the subcommand used to be overwritten by the subparser's
    own False default, so `gsc --json sites` printed a table."""

    def test_json_before_subcommand_survives_the_merge(self):
        for name, argv in SUBCOMMANDS.items():
            with self.subTest(subcommand=name):
                self.assertIs(parse(["--json", *argv]).json, True)

    def test_json_after_subcommand(self):
        for name, argv in SUBCOMMANDS.items():
            with self.subTest(subcommand=name):
                self.assertIs(parse([*argv, "--json"]).json, True)

    def test_json_absent_is_false_everywhere(self):
        for name, argv in SUBCOMMANDS.items():
            with self.subTest(subcommand=name):
                self.assertIs(parse(argv).json, False)

    def test_sites_prints_json_when_the_flag_leads(self):
        entries = [{"siteUrl": "sc-domain:example.com", "permissionLevel": "siteOwner"}]
        api = MagicMock()
        api.sites.return_value.list.return_value.execute.return_value = {"siteEntry": entries}
        out = io.StringIO()
        with patch.object(gsc, "service", return_value=api), contextlib.redirect_stdout(out):
            self.assertEqual(gsc.main(["--json", "sites"]), 0)
        self.assertEqual(json.loads(out.getvalue()), entries)


class CredentialsFlagPosition(unittest.TestCase):
    """--credentials has the same two positions and the same SUPPRESS guard."""

    def test_credentials_before_and_after_subcommand(self):
        for name, argv in SUBCOMMANDS.items():
            with self.subTest(subcommand=name, position="before"):
                self.assertEqual(parse(["--credentials", "/k.json", *argv]).credentials, "/k.json")
            with self.subTest(subcommand=name, position="after"):
                self.assertEqual(parse([*argv, "--credentials", "/k.json"]).credentials, "/k.json")

    def test_absent_credentials_fall_back_to_the_environment(self):
        env = {"HOV_STACK_GOOGLE_CREDENTIALS": "/from-env.json"}
        with patch.dict(os.environ, env):
            for name, argv in SUBCOMMANDS.items():
                with self.subTest(subcommand=name):
                    self.assertEqual(parse(argv).credentials, "/from-env.json")


class QueryWindow(unittest.TestCase):
    """The window spans days + 1 inclusive days ending today minus lag. Scripts
    that pull baselines or compare periods are built on that span, so a change
    to it must be deliberate."""

    def body_for(self, argv):
        class FixedDate(real_datetime.date):
            @classmethod
            def today(cls):
                return cls(2026, 11, 2)

        api = MagicMock()
        api.searchanalytics.return_value.query.return_value.execute.return_value = {"rows": []}
        with patch.object(gsc, "service", return_value=api), patch.object(gsc, "date", FixedDate), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gsc.main(argv), 0)
        return api.searchanalytics.return_value.query.call_args.kwargs["body"]

    def test_default_window(self):
        body = self.body_for(["query", "--site", "example.com"])
        self.assertEqual((body["startDate"], body["endDate"]), ("2026-10-03", "2026-10-31"))

    def test_days_and_lag(self):
        body = self.body_for(["--json", "query", "--site", "example.com", "--days", "7", "--lag", "10"])
        self.assertEqual((body["startDate"], body["endDate"]), ("2026-10-16", "2026-10-23"))


class RowLimitTests(unittest.TestCase):
    """A result cut at the row limit must say so; a complete one must not."""

    def run_with(self, available, argv):
        """Answer like Google does: at most rowLimit of the `available` rows."""
        rows = [
            {"keys": [f"q{i}"], "clicks": 1, "impressions": 2, "ctr": 0.5, "position": 3.0}
            for i in range(available)
        ]
        api = MagicMock()
        query = api.searchanalytics.return_value.query
        query.side_effect = lambda siteUrl, body: MagicMock(
            **{"execute.return_value": {"rows": rows[: body["rowLimit"]]}}
        )
        out, err = io.StringIO(), io.StringIO()
        with patch.object(gsc, "service", return_value=api), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(gsc.main(["--json", *argv, "--site", "example.com"]), 0)
        return json.loads(out.getvalue()), err.getvalue(), query.call_args.kwargs["body"]["rowLimit"]

    def test_warns_only_when_a_row_was_left_out(self):
        for command in ("query", "pages"):
            for available, warns in ((0, False), (4, False), (5, False), (6, True)):
                with self.subTest(command=command, available=available):
                    rows, err, _ = self.run_with(available, [command, "--limit", "5"])
                    self.assertEqual([r["keys"][0] for r in rows], [f"q{i}" for i in range(min(available, 5))])
                    self.assertEqual("WARNING" in err, warns)

    def test_default_limit_warns(self):
        rows, err, _ = self.run_with(101, ["query"])
        self.assertEqual(len(rows), 100)
        self.assertIn("first 100 rows", err)

    def test_a_limit_below_one_is_refused(self):
        # The spare row would turn 0 into a valid request with an empty answer.
        for limit in ("0", "-1"):
            with self.subTest(limit=limit), self.assertRaises(SystemExit) as stop:
                self.run_with(5, ["query", "--limit", limit])
            self.assertEqual(stop.exception.code, 2)

    def test_full_page_at_googles_maximum_warns(self):
        # Google rejects a rowLimit above 25,000, so there is no spare row to ask for.
        for available, warns in ((gsc.MAX_ROWS - 1, False), (gsc.MAX_ROWS, True)):
            with self.subTest(available=available):
                rows, err, asked = self.run_with(available, ["query", "--limit", str(gsc.MAX_ROWS)])
                self.assertEqual((len(rows), asked), (available, gsc.MAX_ROWS))
                self.assertEqual("WARNING" in err, warns)


if __name__ == "__main__":
    unittest.main()
