# Bounded Colab compute, keyless streaming storage, and verified Deep Think packets

Status: implemented 2026-12-14 across `hov-stack` (`#1373`, `#1374`, `#1389`, `#1402`). Covers the `compute-pool` Colab execution adapter (`bin/colab_runner.py`), the keyless GCS streaming data plane (`bin/colab_storage.py`), truthful OMP model receipts (`plugins/hov/scripts/hov`), and the fail-closed Gemini Deep Think browser-DOM research packet CLI (`bin/deep-think`).

Since the original decision, the same job commands support Azure credit (`#1919`), look across venues for a job (`#1927`) and offer [Kaggle or Colab for small offline jobs](../../harness/data-source-clis.md#a-small-offline-job-after-checking-home-capacity) (`#2051`).

Colab can grant a runtime after the caller exits. The runner now matches unclaimed runtimes to recent local leases by `notebook_hash` (`#1848`). A match lets the sweep release an expired runtime after the grace period without a job retry. Unmatched runtimes stay external. `#1439` tracks stricter checks for a runner still allocating or recovering a lease.

Date 2026-12-14. This record documents the architectural decisions, measured runs, failure modes caught in production, and explicit non-claims for integrating subscription-included Google Colab runtimes and Gemini Deep Think into an agent fleet without breaking local-first defaults, billing boundaries, or artifact provenance.

## Problem

An agent fleet running across local workstations, subscription-included cloud runtimes, and metered GPU rentals runs into four recurring failure modes:

1. **Fragmented job interfaces and silent routing.** If every cloud venue invents its own launch flags and lifecycle semantics, agents either avoid the venue or leak cloud spend onto workloads that belong on free local hardware.
2. **Broken ownership and destructive cleanup.** The official `google-colab-cli` tracks friendly session names in local state *after* remote allocation succeeds. A crash between remote allocation and local persistence leaves an unnamed remote runtime; a naive sweep that destroys "all active assignments" or relies only on friendly names either leaks billable runtimes or kills unrelated browser notebooks.
3. **The 64 MiB data wall and runtime revocations.** `colab_cli.contents.ContentsClient` reads entire files into memory, base64-encodes them, and submits them inside a single JSON HTTP body — unusable for multi-gigabyte datasets or LoRA checkpoints. Conversely, invoking `rclone` inside Colab VMs triggers automated runtime revocations (`googlecolab/google-colab-cli#364`, observed from 2026-12-12 onward).
4. **Silent model or mode downgrades.** Launchers that log the *requested* model instead of the executed session model miscount fallback runs. Browser wrappers that pass `--file` attachments to Oracle's Gemini Deep Think path silently downgrade from the Deep Think DOM flow to private HTTP cookie mode (`selectGeminiExecutionMode`).

## Architecture

```mermaid
flowchart LR
  Agent["Agent / Operator"] -->|"local default (free)"| Local["Local host fleet"]
  Agent -->|"compute-pool run selects Colab"| Runner["compute-pool / colab_runner.py"]
  Runner -->|"persisted notebook_hash UUID"| ColabAPI["Colab SDK (isolated ADC)"]
  Runner -->|"keyless IAM impersonation"| Signer["gcloud storage sign-url (V4)"]
  Signer -->|"single-object GET/PUT URLs (unlinked pre-exec)"| VM["Transient Colab VM"]
  GCS["Private GCS Staging Bucket (UBLA + PAP)"] <-->|"pure curl streaming (no rclone)"| VM
  VM -->|"SHA-256 verified outputs + .complete"| Runner
  Runner -->|"independent GCS size + MD5 verify"| Manifest["Atomic manifest.json"]
  Agent -->|"deep-think run (inline text sources)"| DT["bin/deep-think + flock"]
  DT -->|"fail-closed DOM markers"| Chrome["Loopback Chrome CDP"]
```

## Five invariants

1. **Choose the venue before submission.** `fleet` checks local machines. `compute-pool run` defaults to Colab, just like `--venue colab`. Opting into `--venue included` checks Kaggle fit and weekly quota first, then considers Colab, never a cash rental. Quota is not a reservation. For `included`, the submitting host binds the key to the venue before launch so a lost reply cannot send a retry to a second provider. Unknown adapters raise a usage error rather than selecting another provider.
2. **Identify Colab runtimes by `notebook_hash`.** Before calling `Client.assign()`, `colab_runner.py` stores a deterministic UUIDv5 and a lease. A retry uses that identifier to find an existing assignment. `job-cancel` can release the job's runtime immediately. `compute-pool sweep --apply` waits for lease expiry and grace. Neither treats unrelated browser sessions as runner-owned.
3. **Separate billing surfaces, never synthetic dollar conversions.** Subscription compute units (`colab_compute_units`), promotional/paid Google Cloud dollars, Antigravity subscription quota, and web-UI quotas stay distinct fields in receipts with explicit `observed_at` timestamps. Compute-unit balances are never converted into synthetic USD estimates. Unknown or stale readings remain `null`/`unknown`.
4. **Keyless single-object streaming with triple integrity checks.** Datasets (`datasets/<name>/<sha256[:16]>/package.tar`) and checkpoints (`checkpoints/<id>/gen-<n>-<attempt>/checkpoint.tar.gz`) live in a private GCS bucket with Uniform Bucket-Level Access and Public Access Prevention enforced. The control plane mints short-lived single-object V4 Signed URLs via keyless IAM impersonation (`gcloud storage sign-url --impersonate-service-account=...`) with zero user-managed JSON keys. Signed URLs are never written to bindings, manifests, or receipts, and the remote supervisor unlinks `urls.json` (`0600`) before spawning user code. Integrity is checked at every boundary:
   - Control-plane dataset upload checks GCS `size` + `md5_hash` (for single objects) or `size` + `crc32c_hash` (for GCS parallel composite uploads >150 MiB, where GCS omits `md5_hash`).
   - Remote VM `curl` downloads verify the full archive **SHA-256** before `tarfile.extractall(..., filter="data")` onto runtime-local disk.
   - Remote VM checkpoint `curl -X PUT` uploads (triggered on exit 0 or presence of `$HOV_CHECKPOINT_OUT/.complete`) are independently verified by the control plane against GCS `size` + server-computed `md5_hash` before atomically publishing `manifest.json`, while retaining all prior generations.
5. **No silent hardware, model, or mode downgrades.**
   - Before staging inputs, the Colab runner probes live `nvidia-smi` / `/proc/meminfo` and refuses + releases on hardware mismatch (never silently downgrading an `sm_90a` / H100 request to another GPU). Docker daemons, deepfake/face-swap workloads, and remote proxy/web serving are refused pre-allocation.
   - `hov launch --harness omp --json` reads the executed provider and model from the native session JSONL rather than echoing the requested CLI argument.
   - `bin/deep-think` (`bin/deep_think.py` + zero-dependency native Node CDP driver `bin/deep_think_cdp.mjs`) inlines SHA-256-hashed UTF-8 sources directly into the prompt, holds a per-endpoint `flock`, opens and always closes its own dedicated Chrome tab (`Target.createTarget` / `Target.closeTarget`), auto-discovers the signed-in Google AI Ultra `/u/N/app` session, enables Temporary Chat by default, selects and independently verifies the requested Gemini 4 model (`carbon`|`neon`|`hydrogen`) and thinking level (`high`|`medium`|`low`) via DOM `aria-label` + `aria-checked="true"` before submitting, and marks sign-in, non-Ultra, or UI-control failures `blocked` (exit 4) instead of silently downgrading or rerouting to a paid API.

## Observed measurements and defects caught live

Every figure below comes from an observed run on the author's workstation on 2026-12-14. None is a guarantee for other accounts or regions.

| Run | Surface & hardware | Measured result | Defect caught or verified behavior |
|---|---|---|---|
| Pass 1 live GPU smoke + CUDA checks | Colab L4 / A100 | Allocated, probed `nvidia-smi`, verified outputs, confirmed `cleanup_status: released`. | Caught `google-colab-cli 0.8.1` field names (`paid_compute_units_balance`, `consumption_rate_hourly`), double-encoded remote JSON launch args, and `H100 + shape=hm` returning HTTP 400 (fixed to send `shape=hm` only for `CPU`/`T4`/`A100`). |
| Live concurrent GPU workload | Colab `NVIDIA A100-SXM4-40GB` (12 vCPU, 89.6 GB RAM, CUDA 13.0) | First run failed at minute 19 in Stage 2 DPO (`cleanup_status: released` automatically); second run completed in 28 min with SHA-256-verified outputs while a separate CPU streaming job ran concurrently. | Confirmed scoped lease isolation across concurrent jobs and motivated mid-run Stage 1 checkpointing via `$HOV_CHECKPOINT_OUT/.complete` so Stage 2 crashes never discard Stage 1 training. |
| Pass 2 dataset staging | Private regional GCS (`us-central1`, UBLA + PAP, 0 SA keys) | Staged a frozen 1.80 GB (`1,798,440,960` bytes, 860 files) numerical replay archive. | Caught GCS 32-part parallel composite uploads setting `md5_hash: null` and populating `crc32c_hash`; added `crc32c_hash` verification via `gcloud storage hash`, allowing 17.5s deduplicated manifest publish without re-uploading. |
| Pass 2 Runtime 1 (streaming replay + gen-1 commit) | Fresh Colab CPU (`2 vCPU`, 13.6 GB RAM, Python 3.13.18) | Streamed 1.80 GB via `curl` + keyless V4 Signed URL, SHA-256 verified, and extracted in `54.35s`; unmodified numerical replay finished in `399.62s` matching all three frozen output SHA-256s bit-for-bit; uploaded 740 KiB `gen-1` checkpoint in `0.92s`; `cleanup_status: released`. | Proved multi-GB Colab streaming with zero `rclone` revocations and control-plane MD5-verified atomic checkpoint commit. |
| Pass 2 Runtime 2 (cross-runtime restore + gen-2 commit) | Second fresh Colab CPU (distinct runtime ID and hostname) | Restored `gen-1` in `0.45s`, re-verified all three frozen SHA-256s, committed `gen-2` in `0.77s` while retaining `gen-1`, verified local `checkpoint-pull`, `0` active runtimes, and `0` persisted signed URLs across state directories. | Proved end-to-end cross-runtime checkpoint durability and secret-free local receipts. |
| Pass 3 Gemini 4 Ultra live CDP packets (`#1431`) | Native Node CDP (`bin/deep_think_cdp.mjs`) + loopback Chrome CDP (`gemini-4-carbon`, `High Extra thorough`, `Ultra`) | Live probe caught two upstream Oracle `0.23.1` incompatibilities on Dec 2026 Gemini Ultra (hardcoded `/app` vs multi-account `/u/1/app`, and Google replacing legacy Gemini 3 `Tools -> Deep Think` with Gemini 4's mode picker + `Thinking level`) plus Chromium pausing `requestAnimationFrame()` on hidden background tabs. Replaced with zero-dependency native CDP: auto-discovered `/u/1/app` Ultra, verified `Code & complex work 4 Carbon` + `High Extra thorough` in Temporary Chat, inlined the 11.1 KiB ADR, received a 1,713-char adversarial critique in `143.13s`, wrote SHA-256-verified `packet.md` + `receipt.json`, and closed its dedicated tab (`tabs_before=5`, `tabs_after=5`). | Proved unattended, fail-closed Gemini 4 Ultra web-DOM packet capture with zero npm dependencies, zero stray tabs, and zero silent downgrade. |

## What was deliberately not built

- **No general distributed scheduler or idle keepalive pool.** Colab allocations remain bounded per-job leases; `fleet` local admission stays separate from external venues.
- **No static service-account JSON keys.** Keyless IAM impersonation (`roles/iam.serviceAccountTokenCreator` + bucket-scoped `roles/storage.objectAdmin`) removes long-lived private keys from disk and secret stores.
- **No automatic publication of raw model packets.** `bin/deep-think` writes `release_status: "private_capture"` into `.claude/deliverables/deep-think/<run-id>/`; raw model commentary is never auto-published to a public scoreboard or release ledger.

## What receipts prove and what they do not claim

A SHA-256 hash in a `compute-pool`, `fleet`, or `deep-think` receipt proves **byte provenance**: which exact input revision, hardware probe output, archive blob, and output bytes were observed on a named runtime or browser session. It does **not** certify scientific validity, benchmark generalization, or human-level review quality. Project-specific numerical checkers, frozen holdouts, blind human evaluations, and explicit public release gates remain the sole authority for any domain claim.
