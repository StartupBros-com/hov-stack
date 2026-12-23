#!/usr/bin/env python3
"""PreToolUse hook that eat.py gives every scout session. A scout's cards exist only in its final answer,
so a scout stopped at its budget or deadline hands back nothing: on 2026-12-08 one was stopped at 5.35 USD
with no cards. Once eat.py writes the wrap-up file named in TOKEN_EATER_WRAP_FILE (the scout has used most
of its budget or time), this denies every tool call except that final answer, and the denial tells the
scout to answer now with what it has. Before then, or when it cannot read the event, it makes no
decision and the call goes through as usual."""

import json
import os
import sys

FINAL = "StructuredOutput"  # The tool a `claude -p --json-schema` session answers through.
REASON = ("token-eater: this scout has used most of its budget or time. Call no other tool. Answer now "
          "through StructuredOutput with the jobs you have already verified; none is fine, then say why "
          "in skip_reason.")


def main():
    flag = os.environ.get("TOKEN_EATER_WRAP_FILE", "")
    if not flag or not os.path.exists(flag):
        return 0
    try:
        tool = json.load(sys.stdin).get("tool_name")
    except (ValueError, AttributeError):
        return 0
    if not tool or tool == FINAL:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": REASON}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
