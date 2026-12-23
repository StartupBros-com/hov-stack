## Highlights

- hov observe can now send each result to the trace viewer you already use, so a failed check shows up next to the model calls it judged. It is off until you set an address.
- A check you run inside a Claude Code session is recorded on the step that ran it, and can name the helper agent whose work it judged, so each agent keeps its own result.

## Details

Set `HOV_OBSERVE_OTLP_ENDPOINT` to an OTLP/HTTP JSON traces URL and `run` and `verify` post one span each: the exit status, `passed` or `failed`, and the labels you gave the check. The command, its arguments and its output are never sent. Without the variable nothing is sent, as before.

- Sending waits at most two seconds and never changes the command's exit status. A result that did not arrive says so on stderr and stays in the local store.
- `verify --name LABEL` labels a check, and `--agent ID` says which helper agent's work it judged. `verify TRACE -- COMMAND` works as before and now hangs from the run it checks.
- `hov observe --help` explains every command. A misspelled command or option names the right one, and an empty store says where it looked.
- An older hov cannot read a snapshot that holds a check recorded by this version. This version reads older stores and snapshots.
