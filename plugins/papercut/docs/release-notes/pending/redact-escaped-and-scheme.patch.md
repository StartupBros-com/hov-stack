## Highlights

- A token written straight after a JSON-escaped newline or tab is now redacted.
- An Authorization header with Basic sign-in now has its credential redacted, not the word Basic, also in quoted and JSON forms.

## Upgrade

Nothing to do. Records already in the store are not rewritten; their text is redacted again before it goes into an issue.

## Details

- The same applies to the `token`, `ApiKey`, `Bot` and `Key` schemes, and to bearer tokens, vendor key prefixes and JWTs after `\n`, `\r` or `\t`.
