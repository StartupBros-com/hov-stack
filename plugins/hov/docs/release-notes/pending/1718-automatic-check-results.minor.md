## Highlights

- Test and lint runs in Claude Code now show up in your trace viewer as passed or failed with nothing to wrap. It is off until you set a trace address.
- A failed test run that a pipe hid, such as one cut short with tail, now shows as an error, with the id of the call that ran it.

## Details

With `HOV_OBSERVE_OTLP_ENDPOINT` set, a hook after each Bash call sends one `hov.check` span for each known test runner or linter in the command: a label from a fixed list, `passed`, `failed` or `unclear`, and the `tool_use_id` of the call. Nothing from the command or its output is sent. The hook runs in the background, so no tool call waits for it.

- If you already set the variable for `run` and `verify`, this starts with the update. A collector that filters span names has to let `hov.check` through.
- The result comes from the check's own exit status where the command shows it, and otherwise from the runner's summary line. `docs/observe.md` gives its measured accuracy and what it cannot see.
- Treat it as an observation. `hov observe verify` is still the way to record a result you have to trust.
