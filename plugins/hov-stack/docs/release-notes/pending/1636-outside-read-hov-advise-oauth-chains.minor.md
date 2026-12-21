---
bump: minor
---
- Add caller-aware OAuth fallback chains, per-rung `--effort` and timeouts, short-TTL per-model cooldown (`cooldown.json`), and `attempts[]` telemetry to `outside-read`.
- Fix `hov-advise --lane neon` silently routing tool-less prompts to `claude-haiku-5-5` via adapter `sideRequests` by invoking the unmodified `agy` headless CLI (`gemini-4-neon-xhigh`, `--no-server`, `--settings` strict/deny-all lockdown, `HOV_ADVISE_CHILD=1` full tool denial in `agy-guard`, and fail-closed stream/provenance checks) while refusing helper-redirecting or unverified Gemini gateway profiles.
- Add `--lane grok` (`low`), `--lane opus` (`xhigh`), `--lane mythos` (`xhigh`), per-lane `--effort`, active `agy` caller detection (`ANTIGRAVITY_*`), recursion refusal (`HOV_ADVISE_CHILD=1`), and bounded-budget runtime cross-family failover on `hov-advise --lane auto`.
