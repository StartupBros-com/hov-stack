## Highlights

- Passive compaction outside reads now support caller-aware OAuth fallback chains, per-rung reasoning effort and timeouts, and short cooldowns on failing models.
- Cross-family consults on the Gemini lane now run through the unmodified headless Antigravity CLI with strict text-only tool denial instead of redirecting to a helper model.
- Cross-family consults add Grok, Opus, and Mythos lanes, active Antigravity session detection, recursion guards, and bounded-budget failover across models.

## Details

- `hooks/lib/outside-read.js`: adds `chains` (`claude`, `codex`, `gemini`, `grok`, `default`), `models`, per-rung `--effort` (`low|medium|high|xhigh|max`), `rung_timeout_ms`, short-TTL `cooldown.json` (exempting prompt-specific policy/413 refusals and budget-starved tail timeouts, with cooled-rung demotion), `attempts[]` logging, and ScriptC-safe `loadPlanConfig()`.
- `bin/hov-advise` + `hooks/agy/agy-guard.{js,sh}`: refuses helper-redirecting or unverified Gemini gateway profiles via tool-less `claude` transport, invokes `agy` (`gemini-4-neon-xhigh`, `--no-server`, `--settings` strict deny-all lockdown, `HOV_ADVISE_CHILD=1` full tool denial in `agy-guard`, fail-closed stream/provenance verification), detects active `agy` callers via `ANTIGRAVITY_*`, and adds bounded-budget runtime failover on `--lane auto`.
