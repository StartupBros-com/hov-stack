# Trace one command locally

`hov observe` is opt-in. It records the command's exit status, not its arguments, input or output. A separate command can check the result. No account, hosted viewer, mail link or running service is required for those two steps.

```sh
hov observe run -- python3 -m unittest discover
hov observe list --limit 5
# Use the trace ID printed to stderr by run.
hov observe explain TRACE_ID
hov observe verify TRACE_ID -- python3 -m unittest discover
hov observe failures --limit 10
hov observe export TRACE_ID
```

`run` creates a sampled W3C `TRACEPARENT` for its child. Use one invocation per task. A successful exit is `execution: completed`, not proof the answer was good. `verification` is the exit of the checks you chose: `unknown` without a check, `passed` for zero, `failed` for nonzero, `mixed` for both. We store neither the check's identity nor its output. Pick an independent check that can fail. A missing exit record stays unknown, even if all the model spans say `success: true`. A storage failure after execution warns on stderr and preserves the child's status.

`export` prints the filtered trace as OTLP/HTTP JSON for any OTLP backend. A span that failed gets the OTel status ERROR (`code` 2) and a fixed message built from stored fields: `exit N` for a nonzero `run` or `verify`, `http N` or `terminal error` for a gateway request or attempt, `success=false` for a model call. Viewers that map span status to a level, such as Langfuse, show those spans as errors, so a failed check can be found by level without knowing its trace ID. A cancelled request is not an error, though `failures` still lists its trace. Status is derived on export and never stored.

## Add model calls and gateway attempts

1. Start `hov observe listen --port 4318` in another terminal on the same trusted host. Stop with Ctrl-C. The receiver only listens on `127.0.0.1`. Port 0 chooses an available port and prints the endpoint. Local processes can submit spans; this isn't authenticated evidence or a service to expose to a network.
2. For a compatible gateway on this host, point its optional trace exporter at the same endpoint. HoV Router uses `HOV_ROUTER_OTLP_TRACES_ENDPOINT=http://127.0.0.1:4318/v1/traces` in the **router** environment, not the client's. Don't change existing upstream header policy. Use a test route: clients and providers can forward trace IDs.
3. For a Claude Code build with enhanced telemetry, use a clean environment without inherited OTLP headers or content logging. Pass the tracing variables with `--settings`, for one test invocation. If `settings.json` already sends traces elsewhere, its `env` block overrides variables set in the shell, but `--settings` overrides that block:

```sh
hov observe run -- claude --settings '{"env": {
  "CLAUDE_CODE_ENABLE_TELEMETRY": "1", "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1",
  "CLAUDE_CODE_PROPAGATE_TRACEPARENT": "1", "OTEL_TRACES_EXPORTER": "otlp",
  "OTEL_METRICS_EXPORTER": "none", "OTEL_LOGS_EXPORTER": "none",
  "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/json",
  "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://127.0.0.1:4318/v1/traces"}}' \
  -p 'Reply with OK'
```

The child uses its own model configuration and normal billing. The raw native export can carry sensitive data even with content logging disabled. Send it only to this local receiver, not to a public endpoint or a persistent queue. Only `export` prints the filtered OTLP/HTTP JSON for another viewer. It sends nothing. Export a settled trace once; downstream systems may not deduplicate repeated spans.

## Recover without a viewer

The local SQLite store is the execution journal. The receiver acknowledges accepted spans after the batch commits. `run` and `verify` commit their own exits separately. Neither path waits for a remote viewer or a backup. A stopped viewer does not lose these records. A lost recorder disk does, unless you kept a separate copy.

```sh
# Run with the producer's HOV_STATE_DIR. Choose a new filename each time.
hov observe snapshot /private/backups/pilot-01.jsonl
# Keep the printed sha256 separately in a trusted place. Copy the file off the producer.
# On the recovery host, start with a fresh private state directory.
export HOV_STATE_DIR=/private/recovered-pilot
hov observe replay /private/backups/pilot-01.jsonl --sha256 DIGEST_FROM_SNAPSHOT
hov observe list
hov observe failures
hov observe explain TRACE_ID
```

`snapshot` takes one consistent cut, including incomplete traces, failed checks and late records already committed. It returns `traces`, `spans` and `sha256`. An empty journal is an error. Writes can restart the copy. If `snapshot` reports a busy journal, retry when writes slow down. The destination directory must already exist and support hard links and directory sync. A private file is synced before publication; an existing file is never replaced. Keep only copies with a successful receipt. Nothing schedules or uploads copies. Anything committed after the cut needs the next snapshot. Keep these files private and apply your own retention policy.

Use only snapshots you trust: SHA-256 checks bytes against the receipt, not who wrote them. Unlike the HTTP receiver, `replay` can restore local verdicts. It checks the digest and schema, adds missing rows in one transaction and reports `inserted`. Identical spans are no-ops. A malformed row, conflicting ID or full destination rolls back the batch. Replay into an offline directory, not an active listener: a long restore can hold the writer lock. SQLite can use more pages for identical rows in a different order. Only offline replay allows up to 128 MiB for this reason. A restored journal above 64 MiB remains readable but cannot record new spans. Use a fresh directory for new recordings. Check `orphans` and `unlinked_calls` before treating a trace as complete. Replaying the same file cannot fill a gap already present at capture.

The version 1 checkpoint is JSON Lines: a `hov.journal` version and `spans` count, then rows ordered by trace ID and span ID. Each row is `[trace_id, span_id, parent_id_or_null, name, start_ns, end_ns, fields]`. Keep nanoseconds as exact integers. `export` is still the per-trace viewer format; a viewer export or a provider accounting record is not a recovery copy.

## Reading schema 1

IDs, not clocks, link `hov.run` → `claude_code.interaction` → `claude_code.llm_request` → `hov.router.request` → `hov.router.attempt`. Client retries may produce multiple requests under one call. A gateway retry gets a fresh attempt under the same request. A call's duration includes any wait in front of the gateway. With HoV Router, a wait for a free slot is the gap between the start of the call and the start of its request; the request's own duration excludes it. `headers` is not stream completion. A request can end with `error` even after HTTP 200. `request_errors` counts failed requests, whereas `stream_errors` requires explicit `hov.stream` evidence. `failures` includes failed attempts even if a retry worked, cancellations, model failure flags, failed process exits and failed checks. Look at `execution` and `verification` separately.

`advisor_retries` identifies the specific 400 that triggered an Advisor result repair, the replay status and the request's terminal state. A retry HTTP 200 alone does not prove recovery. `retry_elapsed_ns` measures the interval from rejected headers through the replay's headers or transport failure, including repair work; it excludes subsequent streaming and is not a counterfactual latency estimate. A missing or inconsistent rejected attempt gives null timing. A missing client parent gives a null `call`, even if a sibling ran at the same time.

`orphans` counts references to missing parents in that trace. `unlinked_calls` counts calls with no directly linked router request. `requests_without_attempts` can mean a local refusal or a missing export. An absent client span, direct provider path, unsupported transport or dropped batch cannot be reconstructed by matching timestamps. Re-run `explain` after late spans arrive. A repeated trace/span ID with identical normalized data is a no-op. A conflicting replay rejects the whole batch (409).

The receiver accepts uncompressed OTLP/HTTP JSON at `/v1/traces` up to 2 MiB per POST. It retains only known span names, hex IDs, nanosecond timestamps, integer counters and status codes, boolean success and selected provider and terminal categories. Router spans require integer `hov.schema=1`. Unknown spans count as partial rejection. Free text, models, account and session names, prompts, tools' arguments, errors, events and resource attributes are not stored. This filters telemetry, not the client's own logs or the gateway's usage accounting.

The SQLite file `observe-v1.db` lives in the hov state directory. Use the same private `HOV_STATE_DIR` for every command in a pilot. The database stops accepting writes at 64 MiB (temporary SQLite files are separate). A busy or full store returns 503 rather than evicting existing traces. Nothing rotates or uploads the database. Start a new pilot in another private state directory. This is a diagnostic sample, not a billing or audit ledger.
