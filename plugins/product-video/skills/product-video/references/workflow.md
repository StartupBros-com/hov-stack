# Product-tour workflow

## 1. Lock the source contract

Write a bounded manifest before writing composition code. Name the audience, destination, dimensions, target duration, CTA, source for every product claim, and one or more non-empty scenes. Record whether the request is capture-first or screenshot-first.

Do not add unsupported claims to make a scene feel complete. If a visual or claim cannot be traced to the product, brief, or supplied source, remove it.

For a narrated browser tour, write a versioned `NarratedScenarioV1` first: fixed project contract, explicit allowed hosts and routes, bounded actions, chapter timing, and a total-duration budget. A route path must be unambiguous and credential-like selectors are prohibited.

## 2. Prepare safe product material

Prefer committed fixtures for generic repeatable work. For a recipient-specific walkthrough, use that recipient's own read-only account through the supported impersonation flow; never substitute a generic demo account. Follow [capture.md](capture.md) for every live product capture. Remove unrelated or sensitive data before capture; blur-after-recording is a fallback, not the default.

Extract a small brand contract from the product: canvas, surfaces, foreground, accent, type scale, spacing, radius, logo, and density. Generated title cards and overlays should feel native to the product rather than applying a generic video skin.

For narrated media, supply a strict plain-text SRT and either operator-recorded audio or a voice synthesized with `narrated:voice`, which speaks each caption cue and places it at that cue's own start time so the voice cannot drift from the words on screen. Do not open a microphone, and do not clone a real person's voice without their consent. Automatic redaction is still out: the pipeline creates no human-review or redaction receipt, so record any required review outside the run before capture.

## 3. Capture and prepare a narrated source

Use dry run before any CDP attachment:

```bash
pnpm narrated:capture \
  --scenario fixtures/narrated-scenario.example.json \
  --run-id product-tour-v1 \
  --dry-run
```

Only after the operator verifies the approved fixture or intended recipient-visible account state and the installed capability probe passes, make the loopback-only capture. It produces an exclusive local run with `capture.v1.json`, `capture.webm`, and `telemetry.v1.json`. Prepare the source with the operator's audio and captions:

```bash
pnpm narrated:prepare \
  --capture tooling/product-video/public/generated/narrated/product-tour-v1/capture.v1.json \
  --audio /safe/local/narration.wav \
  --captions /safe/local/captions.srt
```

Preparation normalizes narration to 48kHz PCM WAV and creates the immutable `resolved.v1.json`. If trimming source material is necessary, pass both `--start-ms` and `--end-ms`; do not use an implicit source window.

Use `narrated:smoke` for a complete neutral local fixture/render/verify pass when no live browser capture is appropriate.

## 4. Storyboard before motion

Give every scene one job. Specify its source image/clip, title, supporting line, duration, and transition. Let narration determine scene timing when narration exists. Reserve rest frames after information lands; cutting immediately after the final animation makes the work unreadable.

Use one primary motion idea per scene. Reuse the product's visual language; do not repeat a showpiece animation as filler. For `NarratedBrowserTour`, derive camera motion from safe normalized geometry and keep captions in output space so camera transforms cannot crop them.

## 5. Build deterministically

Use the `@kit/product-video` fixture as the reference composition. Parameterize content through a validated manifest. Use `useCurrentFrame()`, `useVideoConfig()`, `interpolate()`, and explicit easing. Clamp interpolation boundaries. Keep source assets local for the render.

Preview the resolved narrated manifest separately from rendering:

```bash
pnpm narrated:studio \
  --manifest tooling/product-video/public/generated/narrated/product-tour-v1/resolved.v1.json

pnpm narrated:render \
  --manifest tooling/product-video/public/generated/narrated/product-tour-v1/resolved.v1.json
```

Studio is an interactive local preview process only. Rendering writes only the run-owned H264/`yuv420p` MP4 path; it does not upload or publish.

## 6. Verify the artifact

Run the package verification command and inspect its generated contact sheet before delivery. Follow [qa.md](qa.md). When the result is user-facing, run a fresh-context visual review of only the contact sheet, storyboard, and checklist so the reviewer is not biased by implementation history.

For narrated runs, invoke `narrated:verify` with the same resolved manifest and its fixed owned MP4 path. Treat missing prerequisites, failed OCR, mismatched provenance, or a skipped required check as non-delivery.

## RecordedTour (existing recordings)

Use this when the footage already exists. Nothing is captured and no browser is attached. Narration, when wanted, comes from `recorded:voice` (ElevenLabs only; see the Narration section of SKILL.md). All commands run from the plugin root (`plugins/product-video`).

1. Author a plan JSON (`kind: recorded-plan`, `schemaVersion: 1`): a unique kebab-case `runId`, a `canvas` (even `width`/`height`, `fps` 24 to 60), a `theme` of seven hex colours (`background`, `surface`, `foreground`, `muted`, `accent`, `captionBackground`, `captionForeground`), `sources` (local `.mp4`, `.mov`, `.webm` or `.mkv`; a relative path resolves from the plan file's folder, an absolute one is used as is), optional `audio` tracks placed at `atMs`, `scenes`, and `captions`. A scene is either a `card` (title, optional eyebrow, lines, and for a closing card `statement`, `emphasis`, `note` and `align`; see SKILL.md) or a `clip` with a `layout` of `device`, `full` or `split`, a `primary` reference (`source`, `startMs`, integer `playbackRate` 1 to 8), a `secondary` reference only for `split`, and an optional heading. Every scene has a `durationMs`: at least 1000 for a card, 500 for a clip. A closing card's `statement` is a list of up to three lines. Total length is at most 10 minutes. `fixtures/recorded-plan.example.json` is a complete plan and `fixtures/recorded-narration.example.json` its script; start from them.
2. Captions belong to clip scenes and use the primary source's clock, so a caption keeps its place when `startMs` or `playbackRate` changes. They must lie inside the scene's source window and must not overlap within a scene.
3. Prepare, render and verify:

   ```bash
   pnpm recorded:prepare --plan /safe/local/plan.json
   pnpm recorded:render --manifest public/generated/recorded/<run-id>/resolved.v1.json
   pnpm recorded:verify \
     --manifest public/generated/recorded/<run-id>/resolved.v1.json \
     --input out/recorded/<run-id>/recorded-tour.mp4 \
     --ocr required
   ```

   Prepare re-encodes each source to constant frame rate H264 so frame numbers are exact, converts audio to 48kHz WAV, and refuses a plan whose source window, audio or captions do not fit.

   Render opens half the machine's cores as browser tabs, at most 4, and every tab decodes every source clip. If the render is killed for memory, pass a lower `--concurrency` (for example `--concurrency 2`). A render that exits 1 with `Timed out after 25000 ms while trying to connect to the browser` met a host too busy to start Chrome in Remotion's 25 s; run it again once the load drops.

   Render looks for Chrome at `--browser-executable`, then `REMOTION_BROWSER_EXECUTABLE`, then the usual Linux paths (`/usr/bin/google-chrome`, `/usr/bin/chromium`, `/snap/bin/chromium`) and the macOS app bundles (`/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`, `/Applications/Chromium.app/Contents/MacOS/Chromium`); the error lists every path it tried.

   A render that exits with `Page crashed!` lost a browser tab. It was seen twice at `--concurrency 1`, the lowest setting, on a host whose swap was full. Render on another machine with free memory instead. Check out the same branch there, run `pnpm install --frozen-lockfile` in this plugin's folder, copy `public/generated/recorded/<run-id>/` across (its asset paths are relative), render, and copy the whole `out/recorded/<run-id>/` folder back: it holds the render's marker as well as the MP4. Then verify where the plan and voiced files are. Render needs Chrome but no system FFmpeg or FFprobe; verify needs system FFmpeg, FFprobe and Tesseract but no browser.

   Verify fails a render whose frame 0 is a one-frame glitch: one macOS render showed a tiled copy of the title card's eyebrow on frame 0 only. Render it again with `--force`.

4. `pnpm recorded:smoke` builds neutral synthetic media (burned-in frame numbers, a tone) and runs the whole path; `--silent` omits audio.
5. To narrate, write a `narration.json` and run `recorded:voice` before prepare, then prepare the voiced plan it writes: plan -> `narration.json` -> `recorded:voice` -> `recorded:prepare --plan <out-dir>/plan.json` -> render -> verify. `pnpm recorded:voice-smoke` checks that path offline. Narration lengthens a clip to fit its speech, so leave unused footage after each clip, about as long as its speech, before the next clip starts. A lengthened clip that would run past its source or into another clip's footage is refused after the read is paid for. The read is saved in `<out-dir>/read/`, so move the scenes and run again with the same `--out-dir`; a different `--out-dir` pays for a new read.

Not supported in V1: picture-in-picture, a studio command, custom font files, transitions beyond a hard cut. Sound effects go in as audio tracks with `role: 'effect'`.

### Music

Music fits after voice and before prepare: plan -> `narration.json` -> `recorded:voice` -> get music -> add an audio track with `role: 'music'` and its `licence` to `<out-dir>/plan.json` -> `recorded:prepare` -> render -> verify. Get music at least as long as the voiced cut: prepare trims a longer track and fades its last 1.5 s, but cannot stretch a shorter one. Sources, licence rules and levels are in the Music section of SKILL.md. After verify, paste the `Music credits` lines of `VERIFY.md` into the video description.
