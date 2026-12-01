import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  buildTrackMixArgs,
  clipArgs,
  decodeToWavArgs,
  loudnormArgs,
  narrationTrackDurationMs,
  nextLoudnormAim,
  parseLoudnormJson,
} from './narration-audio';
import { assertAudioFitsTimeline } from './recorded-prepare';
import {
  framesToMs,
  getTotalFrames,
  resolveSceneFrames,
} from './recorded-timeline';

/** Captured from `ffmpeg -af loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json` on a 3 s sine. */
const capturedStderr = `Stream mapping:
  Stream #0:0 -> #0:0 (pcm_s16le (native) -> pcm_s16le (native))
Press [q] to stop, [?] for help
Output #0, wav, to 'out.wav':
  Metadata:
    ISFT            : Lavf60.16.100
  Stream #0:0: Audio: pcm_s16le ([1][0][0][0] / 0x0001), 48000 Hz, mono, s16, 768 kb/s
[out#0/wav @ 0x57072cd4d900] video:0kB audio:281kB subtitle:0kB other streams:0kB global headers:0kB muxing overhead: 0.027083%
[Parsed_loudnorm_0 @ 0x57072cd54d00]
{
\t"input_i" : "-21.85",
\t"input_tp" : "-18.06",
\t"input_lra" : "0.00",
\t"input_thresh" : "-31.85",
\t"output_i" : "-15.95",
\t"output_tp" : "-12.18",
\t"output_lra" : "0.00",
\t"output_thresh" : "-25.95",
\t"normalization_type" : "dynamic",
\t"target_offset" : "-0.05"
}
`;

test('loudnorm output is parsed from the last JSON block of stderr', () => {
  const parsed = parseLoudnormJson(capturedStderr);
  assert.equal(parsed.inputI, -21.85);
  assert.equal(parsed.inputTp, -18.06);
  assert.equal(parsed.inputLra, 0);
  assert.equal(parsed.outputI, -15.95);
  assert.equal(parsed.outputTp, -12.18);
  assert.ok(Math.abs(parsed.gainDb - 5.9) < 1e-9);
});

test('the last block wins, silence is -inf, and a missing block is refused', () => {
  const two = `{"input_i":"-1","input_tp":"-1","input_lra":"0","output_i":"-1","output_tp":"-1"}\n${capturedStderr}`;
  assert.equal(parseLoudnormJson(two).inputI, -21.85);
  const silent = capturedStderr.replace('"-21.85"', '"-inf"');
  assert.equal(parseLoudnormJson(silent).inputI, -Infinity);
  assert.throws(
    () => parseLoudnormJson('no summary here'),
    /no loudnorm summary/,
  );
  assert.throws(
    () => parseLoudnormJson('{ not json }'),
    /unreadable loudnorm summary/,
  );
  assert.throws(
    () => parseLoudnormJson('{"input_i": "-1", "output_i": "-2"}'),
    /no input_tp/,
  );
});

test('loudnorm runs once, at the target, to 48 kHz PCM with the requested channels', () => {
  const args = loudnormArgs({
    input: 'in.wav',
    output: 'out.wav',
    channels: 1,
  });
  assert.ok(args.includes('loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json'));
  assert.equal(args[args.indexOf('-ar') + 1], '48000');
  assert.equal(args[args.indexOf('-ac') + 1], '1');
  assert.equal(args[args.indexOf('-c:a') + 1], 'pcm_s16le');
  assert.equal(args.at(-1), 'out.wav');
  assert.equal(args.filter((arg) => arg.startsWith('loudnorm')).length, 1);
  const custom = loudnormArgs({
    input: 'a',
    output: 'b',
    channels: 2,
    integrated: -20,
    truePeak: -2,
    lra: 7,
  });
  assert.ok(custom.includes('loudnorm=I=-20:TP=-2:LRA=7:print_format=json'));
});

test('a short loudnorm pass is retried from the decoded read, aimed past the target by the miss', () => {
  assert.equal(nextLoudnormAim(-16, -16.2), undefined);
  assert.equal(nextLoudnormAim(-16, -15.75), undefined);
  assert.equal(nextLoudnormAim(-16, -17.17), -14.83);
  assert.equal(nextLoudnormAim(-14.83, -16.5), -14.33);
  assert.equal(nextLoudnormAim(-16, -15.4), -16.6);
  assert.equal(nextLoudnormAim(-6, -20), -5);
  assert.equal(nextLoudnormAim(-16, Number.NEGATIVE_INFINITY), undefined);
});

test('the decode step makes plain PCM at the same rate and channels', () => {
  const args = decodeToWavArgs({
    input: 'read.mp3',
    output: 'read.wav',
    channels: 1,
  });
  assert.deepEqual(args.slice(args.indexOf('-i')), [
    '-i',
    'read.mp3',
    '-ar',
    '48000',
    '-ac',
    '1',
    '-c:a',
    'pcm_s16le',
    '-y',
    'read.wav',
  ]);
});

test('a clip is trimmed, retimed from zero, faded 15 ms each way, stereo at 48 kHz', () => {
  const args = clipArgs({
    input: 'read.wav',
    output: 'clip.wav',
    startS: 2.5,
    endS: 6.3,
  });
  const filter = args[args.indexOf('-af') + 1]!;
  assert.equal(
    filter,
    'atrim=start=2.500000:end=6.300000,asetpts=N/SR/TB,afade=t=in:st=0:d=0.015,afade=t=out:st=3.785000:d=0.015',
  );
  assert.equal(args[args.indexOf('-ar') + 1], '48000');
  assert.equal(args[args.indexOf('-ac') + 1], '2');
  assert.equal(args[args.indexOf('-c:a') + 1], 'pcm_s16le');
  assert.throws(
    () => clipArgs({ input: 'a', output: 'b', startS: 1, endS: 1.02 }),
    /too short/,
  );
});

test('decode can cut the read short, and leaves the argument list alone otherwise', () => {
  const plain = decodeToWavArgs({
    input: 'a.mp3',
    output: 'b.wav',
    channels: 2,
  });
  assert.equal(plain.includes('-t'), false);
  const cut = decodeToWavArgs({
    input: 'a.mp3',
    output: 'b.wav',
    channels: 2,
    maxDurationMs: 4_250,
  });
  assert.equal(cut[cut.indexOf('-t') + 1], '4.250');
  // `-t` is an output option: it follows the input and precedes the output.
  assert.ok(cut.indexOf('-t') > cut.indexOf('a.mp3'));
  assert.ok(cut.indexOf('-t') < cut.indexOf('b.wav'));
});

test('loudnorm takes a target and a true-peak ceiling, defaults unchanged', () => {
  const music = loudnormArgs({
    input: 'a.wav',
    output: 'b.wav',
    channels: 2,
    integrated: -16,
    truePeak: -2,
  });
  assert.match(music[music.indexOf('-af') + 1]!, /^loudnorm=I=-16:TP=-2:/);
  const narration = loudnormArgs({
    input: 'a.wav',
    output: 'b.wav',
    channels: 2,
  });
  assert.match(narration[narration.indexOf('-af') + 1]!, /I=-16:TP=-1\.5:/);
  // The next aim is measured against the target it was given.
  assert.equal(nextLoudnormAim(-20, -20.4, -20.2), undefined);
  assert.equal(nextLoudnormAim(-16, -17.5, -16), -14.5);
});

test('the track mix delays each clip to its scene and is exactly as long as the frames', () => {
  const args = buildTrackMixArgs({
    clips: [
      { id: 'one', startMs: 0, path: 'one.wav' },
      { id: 'two', startMs: 2_900, path: 'two.wav' },
    ],
    totalFrames: 300,
    fps: 30,
    outputPath: 'narration.wav',
  });
  const filter = args[args.indexOf('-filter_complex') + 1]!;
  assert.match(filter, /\[1:a\]adelay=0\|0/);
  assert.match(filter, /\[2:a\]adelay=2900\|2900/);
  assert.equal(args[args.indexOf('-t') + 1], '10.000');
  assert.equal(args[args.indexOf('-ar') + 1], '48000');
  assert.equal(args[args.indexOf('-ac') + 1], '2');
  assert.equal(args.at(-1), 'narration.wav');
});

test('the narration track is never refused because per-scene rounding adds a millisecond', () => {
  // framesToMs(50) = 1667, so three such scenes sum to 5001 ms while 150 frames are 5000 ms.
  for (const frames of [
    [50, 50, 50],
    [51, 51, 51],
    [49, 49, 49],
    [50, 51, 49],
  ]) {
    const scenes = frames.map((count, index) => ({
      id: `s${index}`,
      durationMs: framesToMs(count, 30),
    }));
    const sceneFrames = resolveSceneFrames(scenes, 30);
    const totalFrames = getTotalFrames(sceneFrames);
    assert.equal(
      totalFrames,
      frames.reduce((a, b) => a + b, 0),
    );
    const durationMs = narrationTrackDurationMs(totalFrames, 30);
    assert.doesNotThrow(() =>
      assertAudioFitsTimeline(
        [{ id: 'narration', atFrame: 0, durationMs }],
        totalFrames,
        30,
      ),
    );
    // The sum of the rounded scene lengths can differ from the frame-derived total.
    const summed = scenes.reduce((sum, scene) => sum + scene.durationMs, 0);
    assert.ok(Math.abs(summed - durationMs) <= scenes.length);
  }
  // Three 50-frame scenes: the naive sum would be one millisecond over.
  assert.equal(narrationTrackDurationMs(150, 30), 5_000);
});
