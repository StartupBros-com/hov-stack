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

## Add model calls and gateway attempts

1. Start `hov observe listen --port 4318` in another terminal on the same trusted host. Stop with Ctrl-C. The receiver only listens on `127.0.0.1`. Port 0 chooses an available port and prints the endpoint. Local processes can submit spans; this isn't authenticated evidence or a service to expose to a network.
2. For a compatible gateway on this host, point its optional trace exporter at the same endpoint. HoV Router uses `HOV_ROUTER_OTLP_TRACES_ENDPOINT=http://127.0.0.1:4318/v1/traces` in the **router** environment, not the client's. Don't change existing upstream header policy. Use a test route: clients and providers can forward trace IDs.
3. For a Claude Code build with enhanced telemetry, use a clean environment without other exporters, inherited OTLP headers or content logging. For one test invocation:

```sh
CLAUDE_CODE_ENABLE_TELEMETRY=1 CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1 \
CLAUDE_CODE_PROPAGATE_TRACEPARENT=1 OTEL_TRACES_EXPORTER=otlp \
OTEL_METRICS_EXPORTER=none OTEL_LOGS_EXPORTER=none \
OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/json \
OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://127.0.0.1:4318/v1/traces \
hov observe run -- claude -p 'Reply with OK'
```

The child uses its own model configuration and normal billing. The raw native export can carry sensitive data even with content logging disabled. Send it only to this local receiver, not to a public endpoint or a persistent queue. Only `export` prints the filtered OTLP/HTTP JSON for another viewer. It sends nothing. Export a settled trace once; downstream systems may not deduplicate repeated spans.

## Reading schema 1

IDs, not clocks, link `hov.run` → `claude_code.interaction` → `claude_code.llm_request` → `hov.router.request` → `hov.router.attempt`. Client retries may produce multiple requests under one call. A gateway retry gets a fresh attempt under the same request. `headers` is not stream completion. A request can end with `error` even after HTTP 200. `request_errors` counts failed requests, whereas `stream_errors` requires explicit `hov.stream` evidence. `failures` includes failed attempts even if a retry worked, cancellations, model failure flags, failed process exits and failed checks. Look at `execution` and `verification` separately.

`advisor_retries` identifies the specific 400 that triggered an Advisor result repair, the replay status and the request's terminal state. A retry HTTP 200 alone does not prove recovery. `retry_elapsed_ns` measures the interval from rejected headers through the replay's headers or transport failure, including repair work; it excludes subsequent streaming and is not a counterfactual latency estimate. A missing or inconsistent rejected attempt gives null timing. A missing client parent gives a null `call`, even if a sibling ran at the same time.

`orphans` counts references to missing parents in that trace. `unlinked_calls` counts calls with no directly linked router request. `requests_without_attempts` can mean a local refusal or a missing export. An absent client span, direct provider path, unsupported transport or dropped batch cannot be reconstructed by matching timestamps. Re-run `explain` after late spans arrive. A repeated trace/span ID with identical normalized data is a no-op. A conflicting replay rejects the whole batch (409).

The receiver accepts uncompressed OTLP/HTTP JSON at `/v1/traces` up to 2 MiB per POST. It retains only known span names, hex IDs, nanosecond timestamps, integer counters and status codes, boolean success and selected provider and terminal categories. Router spans require integer `hov.schema=1`. Unknown spans count as partial rejection. Free text, models, account and session names, prompts, tools' arguments, errors, events and resource attributes are not stored. This filters telemetry, not the client's own logs or the gateway's usage accounting.

The SQLite file `observe-v1.db` lives in the hov state directory. Use the same private `HOV_STATE_DIR` for every command in a pilot. The database stops accepting writes at 64 MiB (temporary SQLite files are separate). A busy or full store returns 503 rather than evicting existing traces. Nothing rotates or uploads the database. Start a new pilot in another private state directory. This is a diagnostic sample, not a billing or audit ledger.
