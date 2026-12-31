"""The credential shapes recall masks. Written by tests/hov-recall-plugin.test.py --write; do not edit.

The first part is from bin/papercut.py and the rest from scripts/session-search.py, in the hov-stack repo."""
from __future__ import annotations

import re

_KEY_BLOCK = (r"(-----BEGIN [A-Z ]*PRIV" + r"ATE KEY-----)[\s\S]*?"
              r"(-----END [A-Z ]*PRIV" + r"ATE KEY-----)")

# Where a credential can start: a word boundary, or straight after an encoded
# separator (a literal \n, \u000a, %0A, a colour code), which ends in a word character
# and so hides the boundary. Each rule captures it, so the text keeps it.
_EDGE = (r"(?:\b|\\[bfnrtv0]|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|%[0-7][0-9a-fA-F]"
         r"|(?:\x1b|\\(?:u001[bB]|x1[bB]|033|e))\[[0-9;]*[A-Za-z])")


def _rule(keep: str, secret: str, flags: int = 0) -> re.Pattern[str]:
    return re.compile(rf"({_EDGE}(?:{keep})){secret}", flags)


# A separator inside a value. A literal \n can be part of a password or the end of the line,
# so a value runs on through it and can swallow the next field's name. It then takes that
# field's value too, which would otherwise have no name left to be found by.
_SEP = r"""(?:\\*["'])?\s*[:=]\s*(?:\\*["'])?(?:(?:basic|bearer|token|apikey|bot|key)\s+)?"""

REDACTIONS = [
    (re.compile(_KEY_BLOCK), r"\1<redacted>\2"),
    (_rule(r"bearer\s+", r"[\w./+=-]{12,}", re.I), r"\1<redacted>"),
    (_rule(r"""authorization(?:\\?["'])?\s*[:=]\s*(?:\\?["'])?(?:(?:basic|bearer|token|apikey|bot|key)\s+)?""",
           rf"(?:{_SEP}|[^\s\\]|\\+)+", re.I), r"\1<redacted>"),
    (_rule(r"sk-|ghp_|gho_|ghu_|ghs_|ghr_|github_pat_|xox[abprs]-|AKIA|glpat-", r"[\w-]{8,}"),
     r"\1<redacted>"),
    # Stripe uses an UNDERSCORE (sk_live_/sk_test_), so the hyphenated `sk-` rule
    # above never matched it. Measured gap: a live Stripe key passed through clean.
    (_rule(r"(?:sk|pk|rk)_(?:live|test)_", r"\w{8,}"), r"\1<redacted>"),
    (_rule(r"AIza", r"[\w-]{20,}"), r"\1<redacted>"),                        # Google API key
    (_rule(r"eyJ[\w-]{6,}", r"\.[\w-]{6,}\.[\w-]{6,}\b"), r"\1.<redacted>"),  # bare JWT
    # Single scheme character before :// — earlier prefixes stay untouched in
    # the surrounding text, avoiding backtracking across long word runs while
    # matching the exact same userinfo URLs byte-for-byte.
    (re.compile(r"([\w+.-])://([^\s:@/]+):([^\s@/]+)@"), r"\1://\2:<redacted>@"),
    # No leading \b and no [\w-]{0,64} prefix: any prefix before the secret-bearing
    # name (PGPASSWORD, MYSQL_PWD, GITHUB_TOKEN) is left untouched in the surrounding
    # text rather than captured and echoed back, which avoids O(64*N) backtracking
    # on long blocks while staying byte-identical across all inputs.
    (re.compile(r"((?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key"
                r"|private[_-]?key))((?:\\*[\"'])?\s*[:=]\s*(?:\\*[\"'])?)"
                rf"(?:(?:{_SEP}|[^\s\"'\\,;&)]|\\+[^\s\"'\\,;&)]){{4,}}|[^\s\"',;&)]{{4,}})", re.I),
     r"\1\2<redacted>"),
]

WITHHELD = "[text withheld: the credential redaction rules did not load]"
_KB = "PRIV" + "ATE KEY-----"  # split so secret scanners do not flag this file
_PREFIXES = r"sk-|gh[pousr]_|github_pat_|xox[abprs]-|AKIA|ASIA|glpat-|[spr]k_(?:live|test)_|AIza"
# papercut's _EDGE: where a token may begin, straight after an encoded separator included.
_EDGE = (
    r"(?:\b|\\[bfnrtv0]|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|%[0-7][0-9a-fA-F]"
    r"|(?:\x1b|\\(?:u001[bB]|x1[bB]|033|e))\[[0-9;]*[A-Za-z])"
)
_NAME = (
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)"
)
# Vendors papercut's table does not name: xAI, Groq, Hugging Face, npm, Supabase, PostHog,
# Stripe webhooks, Replicate, Firecrawl, Vercel, Resend. Then a Discord bot's token, a Google
# OAuth client secret, a Tailscale key and a Supabase secret key (its body holds _ and -, which
# the vendor rule's does not).
_VENDORS = (
    r"(?:xai-|gsk_|hf_|npm_|sbp_|phx_|whsec_|r8_|fc-|vcp_|re_[A-Za-z0-9]{6,12}_)"
)
_OTHER_TOKENS = (
    r"(?:[MNO][\w-]{23,27}\.[\w-]{6}\.[\w-]{7}|GOCSPX-|tskey-[a-z]+-|sb_secret_)[\w-]{20}"
)
# A password someone typed in plain words, where papercut's rule for a name before : or =
# does not reach: "sudo pw is x", "**password:** x", "use x as the password". The value holds
# a digit or one of @#$%^&, so "the password is required" stays readable, and a password made
# only of letters stays visible. The same pattern text, piece by piece, is in
# tools/hov-search/src/redact.rs; blanks are spelled out because \s differs there.
_PW = r"(?ai:\b(?:pw|pwd|passwd|password|passcode|passphrase)s?\b)"
_PW_GAP = r"[ \t\r\n\xa0]{1,3}"
_PW_CHAR = r"[^ \t\r\n\xa0\x22`]"
_PW_MARK = r"[0-9@#$%^&]"
_PW_VALUE = (
    r"[\x22'`*_\\(\[]{0,4})(?:"
    + _PW_CHAR + r"{3,64}" + _PW_MARK + _PW_CHAR + r"*|"
    + _PW_CHAR + r"{2}" + _PW_MARK + _PW_CHAR + r"+|"
    + _PW_CHAR + _PW_MARK + _PW_CHAR + r"{2,}|"
    + _PW_MARK + _PW_CHAR + r"{3,})"
)
_PW_NEXT = r"(" + _PW + _PW_GAP + _PW_VALUE
_PW_LATER = (
    r"(" + _PW + r"[^\n]{0,60}?(?:[:=>\u2192]\**[ \t\r\n\xa0]{0,3}|[|,\u2013\u2014-]" + _PW_GAP
    + r"|(?:['\u2019]s|[ \t\r\n\xa0](?ai:is|was|are|be|to|and|or))" + _PW_GAP + r")"
    + r"(?:(?ai:now|still|just|always|currently|maybe|probably|actually|literally|only|it['\u2019]?s)"
    + _PW_GAP + r"){0,2}" + _PW_VALUE
)
_PW_BEFORE = (
    r"(\A|[ \t\r\n\xa0])([^ \t\r\n\xa0]{4,64})(" + _PW_GAP + r"(?ai:is|was|as|for)" + _PW_GAP
    + r"(?:[A-Za-z'\u2019-]{1,12}" + _PW_GAP + r"){0,4}" + _PW
    + r"(?:[ \t\r\n\xa0.,;:!?)\x22'`*|]|\Z))"
)
# One cheap search decides whether a text needs the rules at all. It must match
# wherever a rule below or in papercut's table would change the text (the tests
# check that on every fixture): the key-block header, URL userinfo, a webhook
# path, a token prefix, a JWT, or a secret-bearing name next to : or =. The prefixes
# carry no edge here: the rules decide where a token may begin.
TRIGGER = re.compile(
    _KB + r"|://[^\s:@/]+:[^\s@/]+(?:@|\Z)|webhooks/\d|" + _PREFIXES
    + r"|eyJ|" + _VENDORS + r"[A-Za-z0-9]{20}|" + _OTHER_TOKENS
    + r"|(?i:bearer\s|authorization(?:\\?[\"'])?\s*[:=]|" + _NAME + r"(?:\\*[\"'])?\s*[:=]"
    + r")|" + _PW
)
# Cases papercut's capture text never needed, run after its table:
EXTRA_REDACTIONS = [
    # a key block with no END line: a preview stops at 200 characters
    (
        re.compile(r"(-----BEGIN [A-Z ]*" + _KB + r")(?!<redacted>)[\s\S]+\Z"),
        r"\1<redacted>",
    ),
    # a token cut off at the end of a preview, too short for papercut's {8,}
    (
        re.compile(r"(" + _EDGE + r"(?:" + _PREFIXES + r"))[\w-]{1,7}\Z"),
        r"\1<redacted>",
    ),
    # a URL's password cut off at the end of a preview, before the @ papercut's rule
    # needs. A host and port ending the text look the same, so up to five digits are
    # left alone: a password's first five digits, cut there, stay visible.
    (re.compile(r"(://[^\s:@/]+:)(?!\d{1,5}\Z)[^\s@/]+\Z"), r"\1<redacted>"),
    # AWS STS key id
    (re.compile(r"(" + _EDGE + r"ASIA)[0-9A-Z]{16}\b"), r"\1<redacted>"),
    (
        re.compile(r"(discord(?:app)?\.com/api/webhooks/\d+/)[\w-]{20,}"),
        r"\1<redacted>",
    ),
    # a secret-bearing name in JSON-escaped text (a tool call's input), where
    # papercut's rule stops at the backslash of \". No [\w-]{0,64} prefix: any
    # leading identifier characters stay untouched in surrounding text.
    (
        re.compile(
            r"("
            + _NAME
            + r"(?:\\[\"']\s*[:=]\s*(?:\\[\"'])?|\s*[:=]\s*\\[\"']))[^\s\"'\\,;&)]{4,}",
            re.IGNORECASE,
        ),
        r"\1<redacted>",
    ),
    (
        re.compile(r"(" + _EDGE + _VENDORS + r")[A-Za-z0-9]{20,}"),
        r"\1<redacted>",
    ),
    (re.compile(r"(" + _EDGE + r")" + _OTHER_TOKENS + r"[\w-]*"), r"\1<redacted>"),
    # a password typed in words: right after the word, further on (twice, for "x or y"), before it
    (re.compile(_PW_NEXT), r"\1<redacted>"),
    (re.compile(_PW_LATER), r"\1<redacted>"),
    (re.compile(_PW_LATER), r"\1<redacted>"),
    (
        re.compile(_PW_BEFORE),
        lambda m: m[1] + "<redacted>" + m[3] if re.search(_PW_MARK, m[2]) else m[0],
    ),
]


def redaction_rules():
    return REDACTIONS + EXTRA_REDACTIONS


def apply_redactions(text: str) -> str:
    """Every rule, with no trigger check: redact() must equal this on any text."""
    rules = redaction_rules()
    if rules is None:
        return WITHHELD
    for pattern, replacement in rules:
        text = pattern.sub(replacement, text)
    return text


def redact(text: str) -> str:
    """Text with credentials replaced by <redacted>; returned as it is, at no cost, with no trigger in it."""
    if not text or not TRIGGER.search(text):
        return text
    return apply_redactions(text)
