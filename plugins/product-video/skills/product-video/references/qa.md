# Video QA

Run checks on the rendered artifact, not only the composition source.

## Mechanical checks

The verifier must refuse:

- no video stream;
- zero decoded frames;
- zero or non-finite duration;
- empty files;
- codecs other than H264 for the Phase 1 delivery profile;
- dimensions that differ from the manifest;
- pixel formats other than `yuv420p` for the delivery profile;
- colour tags other than BT.709 matrix, primaries and transfer at limited (`tv`) range. Remotion's default encode uses the
  BT.601 matrix and writes no tags, so players that assume BT.709 for HD shift saturated colours by up to about 19 levels;
  every render now encodes and tags BT.709, and an untagged file fails.

Record codec, dimensions, pixel format, colour, decoded frames, duration, and bytes in `VERIFY.md`.

## NarratedBrowserTour provenance and media checks

Before sampling a narrated render, verify that the resolved V1 manifest exactly binds to its finalized complete capture bundle and telemetry. Refuse a run when its source asset path, marker, project, selected source window, or telemetry differ from the capture bundle.

Probe both source and render. The source must match the complete capture duration before window selection. The rendered file must have H264/`yuv420p`, decoded frames, a duration within the declared frame tolerance, and an audio stream at 48kHz. A syntactically valid manifest without a matching finalized capture is not renderable proof.

Use the fixed run-owned output path:

```bash
pnpm narrated:verify \
  --manifest tooling/product-video/public/generated/narrated/<run-id>/resolved.v1.json \
  --input tooling/product-video/out/narrated/<run-id>/narrated-browser-tour.mp4 \
  --ocr required
```

The narrated verifier samples the alignment marker, semantic telemetry, caption cue midpoints, and output bounds. It writes only the run-owned `VERIFY.md`, labeled snapshots, and contact sheet. Existing tool-owned evidence requires explicit `--force`; unrelated files are not removed.

## Visual samples

Extract every scene midpoint. Around each scene cut, extract one frame 0.1 seconds before and one 0.2 seconds after. Tile the samples into a labeled contact sheet.

For narrated tours, include the capture alignment marker, cursor/click/geometry/route samples that fall in the selected source window, every caption midpoint, and beginning/end bounds.

Inspect for overflow, clipped text, unreadable contrast, accidental black frames, stale UI, visual jumps, inconsistent branding, and whether each scene still communicates one idea. A continuing element should not change position, scale, or direction unexpectedly across a cut. Confirm captions remain legible and are not cropped by camera movement.

## Caption hook

When captions or required on-screen copy are expected, run OCR when Tesseract is available and record each expected caption plus its recognition status, never arbitrary raw OCR or runtime UI text. `--ocr auto` may skip with a concrete unavailable-tool reason; `--ocr required` must fail when OCR cannot run or a required cue is absent at its own midpoint. Verification refuses existing reports or tool-owned snapshots unless `--force` is explicit, and never removes unrelated PNGs from the snapshot directory. It does not redact media or create a human-review/redaction receipt.

OCR is a hook, not proof of editorial correctness. Read the contact sheet too.

## Final report

A green report names every observed command and result. A skipped check is explicit. Do not infer that a video is correct from a green TypeScript build or a successful renderer exit.

## RecordedTour checks

`recorded:verify` checks the render against the resolved manifest and the normalized sources in `public/generated/recorded/<run-id>/`:

- provenance: source and audio digests match the manifest;
- H264, `yuv420p`, manifest dimensions, decoded frames equal to the manifest frame count, duration within tolerance, and a 48kHz audio stream;
- frame match: at 20, 50 and 80 percent of every clip, the render's video rectangle is compared with the source frame the plan says is shown there, as SSIM of the two gray images after a 1.5 px blur (gray, because H264 cannot carry thin coloured text; blurred, because codec noise otherwise moves the score). It must reach the floor, and no neighbouring source frame (n-2 to n+2) that differs from n may score more than 0.002 higher. A neighbour is the same picture as n when no gray pixel differs by more than 8 levels; it carries no timing signal and may tie or edge past n. Captions and a full-layout heading chip are blacked out in both images before comparing. A point proves exact timing only when both immediate neighbours (n-1 and n+1) are observed to differ from n and each scores more than 0.002 lower. More distant frames can fail or leave a point unresolved, but cannot supply missing timing proof. Static or repeated adjacent pictures, a missing side or score, or a differing neighbour within 0.002 of n leave the scene's timing not proven;
- first and last frame: each is decoded at 192x108 in gray and must not be a flat background (fewer than 0.5% of pixels more than 12 levels from the median). A failure reads `frame 0 is a flat background: open on content` or `the last frame is a flat background: hold content on the last frame`; the report rows are `First frame` and `Last frame`;
- opening step: frames 0, 1 and 2 are decoded the same way, and frame 0 fails as a one-frame glitch when its mean gray difference from frame 1 is at least 1.5 levels and more than 3 times the difference from frame 1 to frame 2. The failure reads `frame 0 is a one-frame glitch: frame 0 to 1 differs by <a> gray levels on average, frame 1 to 2 by <b> (limit 3x): render again`; the report row is `Opening step`, with both steps shown either way. The limits come from 33 render files, some copies of one cut: one corrupted macOS frame 0 stepped 3.36 then 0.62, and every clean render whose first step reached 1.5 stepped at most 1.63 times its next step (a card entrance stepped 3.38 then 2.07). The floor keeps a near-static opening (0.02 then 0.00) from failing on the ratio. One corrupted render is all there was to test against;
- caption swaps: two consecutive captions of one scene with a gap of more than one frame and under 1,000 ms fail with `caption <id> leaves an empty caption slot of <n> ms before <id>`; the report row is `Caption swaps`. `recorded:prepare` closes such gaps itself, so this catches a hand-edited manifest;
- required OCR (`--ocr required`) for every caption (read from the caption band crop) and every card title, with characters OCR cannot read, such as emoji, dropped from the expectation;
- narration loudness, when an audio track has `role: 'narration'`: the whole rendered mix, sound effects included, is measured with ffmpeg `loudnorm` and must read -16 +/- 1.5 LUFS integrated with a true peak of at most -1.0 dBTP. The `Narration loudness` row of `VERIFY.md` shows the values, or "not checked: no narration track". This proves that narration is present in the render and at a normal level (a muted or dropped track measures far below the window). It does not prove the words are right, the voice sounds good, or captions match the audio beyond what the script guarantees: listen to it.
- music licence, one `Music licence` row per track with `role: 'music'`: `recorded: <licence> - "<title>" by <creator> (<source>)` when the licence record embedded in the manifest is valid and of an allowed kind, `FAILED: <problem>` (and the run fails) when it is missing or not, and `not checked: no music track`. "Recorded" means a record of an allowed kind exists for the exact audio file, not that the licence is true;
- music credits: `VERIFY.md` has a `Music credits` section with the lines to paste into the video description, or "none required". The JSON line carries them as `musicCredits`;
- music loudness: with music and no narration, the same whole-mix bound (-16 +/- 1.5 LUFS, at most -1.0 dBTP) is measured and its row reads `Music loudness`; with narration it stays `Narration loudness`.

A frame mismatch fails the run, and `VERIFY.md` is still written first so the numbers are readable. Existing evidence needs `--force`. Read the contact sheet as well: SSIM and OCR do not judge layout taste. Look at the first card, a caption swap and the last card: text should be large, left-aligned and fully inside the frame, with no empty panel between two captions.
