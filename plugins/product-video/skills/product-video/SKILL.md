---
name: product-video
description: Build or edit deterministic product walkthroughs, SaaS demo videos, feature tours, launch films, cinematic teasers, narrated browser tours, and captioned screen recordings. Use whenever a user asks to record a product flow, turn app screens into a video, create a walkthrough/demo/promo, improve an existing product video, or mechanically verify a rendered MP4—even when they do not mention Remotion.
compatibility: Requires Node 24, pnpm, FFmpeg/FFprobe, and an installed Chrome-compatible browser. Required narrated OCR verification additionally needs Tesseract. Authenticated capture additionally requires the existing wsl-cdp profile and the plugin's pinned Playwright capture runtime; the only install is the plugin's own frozen lockfile.
---

# Product video

Produce product videos from source-traceable product material. A polished render is not proof of a correct walkthrough: preserve the real interface, keep claims tied to evidence, and verify the final media artifact mechanically and visually.

## Route the request

1. **Launch film, teaser, trailer, sizzle or promo:** read [launch-film.md](references/launch-film.md). **New ProductTour:** read [workflow.md](references/workflow.md).
2. **Narrated browser tour:** read [workflow.md](references/workflow.md), [capture.md](references/capture.md), and [qa.md](references/qa.md). Use `NarratedBrowserTour` V1 rather than modifying the legacy `ProductTour` composition.
3. **Authenticated browser capture:** read [capture.md](references/capture.md) before opening or attaching to a browser.
4. **Existing-video timing or composition edit:** preserve the accepted story and edit only the requested layer; then use [qa.md](references/qa.md).
5. **Recorded footage you already have (screen recordings, phone clips) cut into one video with title cards, captions and optional audio:** read the RecordedTour section of [workflow.md](references/workflow.md) and [qa.md](references/qa.md). Use `RecordedTour` V1; it never captures anything and never touches a browser.
6. **Render or verification only:** use [qa.md](references/qa.md).
7. **External publishing, stock footage or images, or third-party generation other than narration and music:** stop at the boundary in [effects.md](references/effects.md). Do not improvise credentials or publish. Narration and music are in scope: see the Narration and Music sections below. Narration is ElevenLabs only, with the operator's own key, never by cloning a real person's voice without consent.

## Non-negotiable boundaries

- Use real product captures for real product screens. Rebuild only an explicitly stylized scene or one isolated element that must animate. A launch film may rebuild the interface under the rules in [launch-film.md](references/launch-film.md).
- Use either committed fixtures or the intended walkthrough recipient's own read-only account through the product's supported impersonation flow. Never substitute demo data when the request is recipient-specific. Before recording, verify that the viewport contains only recipient-visible product state and no credentials, unrelated customer data, private communications, internal-only values, or secrets. V1 does not redact media or create a human-review/redaction receipt.
- Never automate login, MFA, CAPTCHA, password entry, token entry, or account recovery. Attach only to the dedicated profile after the operator has authenticated it.
- Narrated live capture is loopback-CDP only, fail-closed, and dry-run first. Persist only normalized cursor/click/element geometry/scroll/declared-route telemetry—never URLs, selectors, DOM text, storage, requests, or account data.
- Never install or update third-party skills, CLIs, browser extensions, or providers at runtime. The one install allowed is the plugin's own reviewed lockfile (see [Commands](#commands)); use only what it pins, and follow [UPSTREAM.md](UPSTREAM.md) for provenance. Do not install the Playwright CLI's bundled skill instructions.
- Drive animation from frames. Do not use CSS transitions, CSS keyframes, clocks, or unseeded randomness in rendered compositions.
- Refuse zero-scene plans and zero-frame renders. A successful process exit without content is a failure.
- Render locally by default. Sending or publishing the result requires explicit authorization for that destination.

## Commands

The plugin folder (`<plugin>`) is two levels above the folder holding this file. An update replaces it with a new folder that has no `node_modules`. Once per folder, install its frozen lockfile:

```bash
pnpm --dir <plugin> install --frozen-lockfile
```

Run every command in these docs as `pnpm --dir <plugin> <command>`. It runs inside `<plugin>`: `fixtures/`, `public/` and `out/` paths are there, so give your own files and output folders as absolute paths. When `recorded:verify` or `narrated:verify` passes, the MP4 is also copied to the folder you called from, as `<run-id>.mp4` (`deliveredPath` in its output; a number is added rather than overwriting). Hand over that copy. For `render`, give `--output` an absolute path in the user's folder.

```bash
pnpm capture --help
pnpm render --help
pnpm verify --help
pnpm narrated:capture --help
pnpm narrated:prepare --help
pnpm narrated:studio --help
pnpm narrated:render --help
pnpm narrated:verify --help
pnpm recorded:prepare --help
pnpm recorded:render --help
pnpm recorded:verify --help
pnpm recorded:smoke --help
pnpm recorded:voice --help
pnpm recorded:voice-smoke --help
pnpm voice:list --help
pnpm music:generate --help
pnpm music:search --help
pnpm music:fetch --help
pnpm music:supplied --help
```

Scripts are black boxes: use `--help` before reading their source. The narrated local-only synthetic smoke path is:

```bash
pnpm narrated:smoke
```

It creates ignored neutral media, renders it, and verifies captions with required OCR. A missing FFmpeg, FFprobe, Tesseract, or Chrome-compatible browser is a **non-pass**, not a skipped pass. It never attaches to CDP or captures product/customer data.

## Narrated completion contract

A delivered narrated render includes:

- the run ID, delivered MP4 path, actual duration, and resolved V1 manifest path;
- a finalized capture bundle whose source video and telemetry exactly bind the resolved manifest;
- FFprobe evidence for H264, dimensions, `yuv420p`, BT.709 limited-range colour tags, duration, size, decoded frame count, audio stream, and 48kHz sample rate;
- marker, semantic telemetry, and caption midpoint samples plus the contact sheet;
- required caption OCR status when captions are expected;
- any skipped or non-pass check and its concrete reason;
- the narration source: operator-recorded audio, or the synthesized voice ID and cue count from `narrated:voice`;
- confirmation that no upload or publishing occurred unless it was explicitly requested and separately authorized.

`public/generated/narrated/<run-id>/` and `out/narrated/<run-id>/` are local, ignored, run-owned artifact roots. Do not repoint a run to a different capture or overwrite outputs outside those roots.

## RecordedTour completion contract

`RecordedTour` V1 cuts local recordings into one MP4 with title and closing cards, three clip layouts (`device`, `full`, `split`), plain-text captions and optional audio tracks. Run `recorded:prepare --plan <plan.json>`, then `recorded:render --manifest <resolved.v1.json>`, then `recorded:verify --manifest ... --input ... --ocr required`. `recorded:smoke` runs the whole path on generated neutral media.

A delivered recorded render includes:

- the run ID, delivered MP4 path, actual duration, and resolved manifest path;
- FFprobe evidence for H264, dimensions, `yuv420p`, BT.709 limited-range colour tags, decoded frame count, duration and a 48kHz audio stream (silent when the plan has no audio);
- the frame-match table: for every clip, SSIM against the exact source frame the plan says is shown at 20, 50 and 80 percent, and whether timing is proven for that scene. Static footage is reported as "timing not proven", never as a pass;
- required OCR status for every caption and card title, plus the contact sheet;
- any skipped or non-pass check and its concrete reason;
- confirmation that no upload or publishing occurred.

### Cards, captions and the checks that guard them

A `card` scene has `title` (80 characters), optional `eyebrow` (60), `lines` (up to 6, 140 each) and three optional fields: `statement` (up to 3 lines of 120 characters), `emphasis` (80) and `note` (160), plus `align` (`left`, the default, or `center`). All are plain text; existing plans keep working.

- **Title card** (no `statement` and no `note`): a muted sentence-case eyebrow, then the title at 168 px on a 1080p canvas, then any `lines` as muted text. The title shrinks to fit two lines, never below 84 px; a title that still needs more wraps to a third line at 84.
- **Closing card** (a `statement` or a `note`): a short accent rule, the title, the statement at 64 px bold, `lines` as a bullet list with accent dots, and the `note` small and muted near the bottom. Use `statement` for the one to three sentences the viewer should keep, `lines` for the supporting points, and `note` for a caveat or provenance line.
- **`emphasis`** draws one phrase of the statement in the theme accent colour. It must occur verbatim exactly once in the `statement` lines, or, when there is no statement, exactly once in `lines`; `recorded:prepare` refuses it otherwise and names the phrase. Use one short phrase, not a whole line.
- Cards show content on every frame: nothing fades in from or out to the background, so a cut that opens or ends on a card has a full first and last frame.
- **Captions** are a full-width panel in the bottom band, left-aligned, 56 px on a 1080p canvas, shrinking toward 34 px for a long caption (the band holds two 56 px lines or three 34 px lines, so nothing is clipped). Captions swap instantly: when two captions of one scene leave a gap under 1,000 ms on the output clock, `recorded:prepare` extends the earlier one to the later one's start and reports `captionGapsClosed`. A gap of 1,000 ms or more is kept as deliberate silence.

`recorded:verify` adds four checks and a row for each in `VERIFY.md`:

| Row           | Passes when                                                                        | Failure message                                                                                        |
| ------------- | ---------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| First frame   | frame 0 is content                                                                 | `frame 0 is a flat background: open on content`                                                        |
| Opening step  | frame 0 to 1 changes under 1.5 gray levels on average, or at most 3x frame 1 to 2  | `frame 0 is a one-frame glitch: frame 0 to 1 differs by <a> gray levels on average, ...: render again` |
| Last frame    | the last frame is content                                                          | `the last frame is a flat background: hold content on the last frame`                                  |
| Caption swaps | no gap of more than one frame and under 1,000 ms between two captions of one scene | `caption <id> leaves an empty caption slot of <n> ms before <id>`                                      |

A frame is a flat background when fewer than 0.5% of its pixels differ from the frame's median by more than 12 gray levels. The opening step compares frames 0, 1 and 2 at 192x108 in gray. A cut that opens on fast motion steps evenly; a corrupted frame 0 steps once and then holds. On a glitch, render again with `--force`.

Out of scope for V1, so do not promise them: picture-in-picture, a studio command, custom font files, and transitions beyond a hard cut. Sound effects go in as audio tracks (for example a short synthesized tick per input), with `role: 'effect'`. `public/generated/recorded/<run-id>/` and `out/recorded/<run-id>/` are local, ignored, run-owned roots.

## Narration

Narrate only with ElevenLabs, through `ELEVENLABS_API_KEY`. When the key is missing or ElevenLabs is unreachable, stop and say so; never substitute an operating-system voice or another provider.

- Pick a voice with `pnpm voice:list --model eleven_v4`: your clones come first, newest first, with credits left and each model's cost multiplier. It is read-only.
- **RecordedTour order:** plan -> `narration.json` -> `pnpm recorded:voice` -> `pnpm recorded:prepare` on the voiced `plan.json` it writes -> render -> verify. One continuous read is cut into one clip per scene, loudness-normalized as a whole to -16 LUFS, and each narrated scene grows to fit its speech plus a pause.
- Captions are verbatim lines of the read (`captions` in `narration.json`), so the words on screen match the voice. They go on clip scenes only.
- Pauses come from `padMs` per part (default `--pad-ms 900`); give a longer one before a reveal.
- Sound effects are audio tracks (`role: 'effect'`) and keep their moment inside their scene when scenes stretch.
- The read is saved in `<out-dir>/read/`; a re-run with the same `--out-dir` reuses it with no network call and no key, while a different `--out-dir` or `--fresh` pays for a new one. A read costs about one credit per character times the model's multiplier, so reuse it while iterating on edits that do not change the words.
- `recorded:verify` measures the render's loudness when a track has `role: 'narration'` (see [qa.md](references/qa.md)). `pnpm recorded:voice-smoke` checks the whole narration path offline.
- `NarratedBrowserTour` keeps `narrated:voice`: one request per caption cue, because its cue times are fixed by the capture.

### Script guidance

- Write the script around one concrete situation taken from the real footage, not slogans.
- Caption a result only once the footage shows it.
- Label sped-up spans in the script, so a fast section reads as fast on purpose.
- Open on the problem and close on what the product does.

## Music

A RecordedTour can carry a music bed. It comes from one of three sources, and every track carries a licence record that `recorded:verify` checks.

| Source                           | Command                                                                                                                                             | Licence recorded        |
| -------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------- |
| Generated with ElevenLabs Music  | `pnpm music:generate --prompt <text> --length-ms <3000..300000> --out-dir <dir> [--model music_v2_5] [--fresh]`                                     | `elevenlabs-paid-plan`  |
| Royalty-free library (Openverse) | `pnpm music:search --query <text> [--min-seconds N] [--max-seconds N] [--limit 1..20]`, then `pnpm music:fetch --id <id> --out-dir <dir> [--force]` | `cc0`, `pdm` or `cc-by` |
| Supplied by the operator         | `pnpm music:supplied --file <audio> --statement <text> [--title] [--creator] [--attribution] [--licence-url]`                                       | `supplied`              |

- **Order:** voice first (`recorded:voice`), then get music at least as long as the voiced cut, then `recorded:prepare`. Prepare trims a track that runs past the end and fades its end, so a track shorter than the cut simply ends early.
- **Plan:** an audio track with `role: 'music'` needs `licence`, the path to its `<stem>.licence.json`; `duckDb` (0 to 30, default 15) is optional. `licence` and `duckDb` on any other role are errors. A plan with a music track and no `licence` is refused, which 0.3.5 and 0.3.6 accepted.
- **Allowed licences:** CC0, public domain (`pdm`), CC BY with credit, ElevenLabs Music on a paid plan, and a supplied track with a statement of where it came from and why it may be used. Refused: CC BY-SA (the video would have to be BY-SA), any ND licence (putting music to pictures always adapts it) and any NC licence (rules out commercial demos). `music:search` and `music:fetch` drop and refuse these; do not work around them.
- **ElevenLabs:** instrumental only. A prompt must not name an artist, band, song, album, label or lyrics: such a prompt is refused with a suggested prompt, and the command never retries by itself, because a retry spends allowance. The API needs a paid plan, and each generation uses the plan's music allowance. Read the [ElevenLabs music terms](https://elevenlabs.io/music-terms) and check that your plan covers the use (some plans are for individual use only and some media are excluded). The record states only that the track came from a paid plan; it is not legal advice. One run at a time per `--out-dir`: a second run into the same folder, or a `music:fetch` into it, is refused while the first holds `.music-generate.lock`; if no run is going, delete the lock.
- **Openverse:** anonymous, one search per `music:search` call and one track per `music:fetch`; never loop over results to download in bulk.
- **Mix:** prepare levels music alone so that, with its fades, it plays at -16 LUFS. Under speech it is ducked 15 dB by default (`duckDb`); a pause shorter than 1.5 s counts as speech, so the bed stays down through a paragraph. It fades in over 500 ms and out over the last 1.5 s; on a bed shorter than 8 s both fades shrink together to a quarter of its length. The whole-mix loudness bound is unchanged.
- **Credit line:** `recorded:verify` writes `Music credits` in `VERIFY.md`. Paste those lines into the video description. A CC BY credit ends `Edited for this video: trimmed, faded and level-adjusted.` because the pipeline always trims, fades and re-levels the track. A supplied track's `--attribution` is listed as a required credit, so pass one only when its licence asks for credit.
- **Content ID:** YouTube's Content ID does not check licences, so a correctly licensed track can still be claimed. Put the credit line in the description and keep the `.licence.json` file for a dispute.
- **What verify proves:** the `Music licence` row says `recorded` when a licence record of an allowed kind exists for the exact audio file. It does not prove the licence is true. For a supplied track, the operator vouches for the statement.
