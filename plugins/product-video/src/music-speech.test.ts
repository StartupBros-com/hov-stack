import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import {
  buildSilenceDetectArgs,
  detectSpeechFrames,
  parseSilences,
  speechRangesFromSilences,
  speechSilenceMinS,
  speechSilenceNoiseDb,
} from './music-speech';
import { mediaToolsMissing } from './recorded-test-support';

/** Tone bursts `[startS, endS]` separated by silences, as a 48 kHz stereo WAV. */
function writeBurstWav(
  filePath: string,
  bursts: ReadonlyArray<readonly [number, number]>,
  totalS: number,
) {
  const gate = bursts
    .map(([start, end]) => `between(t,${start},${end})`)
    .join('+');
  const result = spawnSync(
    'ffmpeg',
    [
      '-v',
      'error',
      '-f',
      'lavfi',
      '-i',
      `sine=f=440:r=48000:d=${totalS}`,
      '-af',
      `volume='0.5*(${gate})':eval=frame,aformat=channel_layouts=stereo`,
      '-c:a',
      'pcm_s16le',
      '-y',
      filePath,
    ],
    { encoding: 'utf8' },
  );
  assert.equal(result.status, 0, result.stderr);
}

test('the silence detector uses the documented threshold and minimum pause', () => {
  assert.equal(speechSilenceNoiseDb, -45);
  assert.equal(speechSilenceMinS, 0.35);
  const args = buildSilenceDetectArgs('read.wav');
  assert.equal(
    args[args.indexOf('-af') + 1],
    'silencedetect=noise=-45dB:d=0.35',
  );
});

test('silencedetect output becomes speech ranges, with open and leading silences handled', () => {
  const stderr = [
    '[silencedetect @ 0x1] silence_start: 0',
    '[silencedetect @ 0x1] silence_end: 0.5 | silence_duration: 0.5',
    '[silencedetect @ 0x1] silence_start: 1.25',
    '[silencedetect @ 0x1] silence_end: 2 | silence_duration: 0.75',
    '[silencedetect @ 0x1] silence_start: 3',
  ].join('\n');
  const silences = parseSilences(stderr, 3.5);
  assert.deepEqual(silences, [
    [0, 0.5],
    [1.25, 2],
    [3, 3.5],
  ]);
  assert.deepEqual(speechRangesFromSilences(silences, 3.5), [
    [0.5, 1.25],
    [2, 3],
  ]);
  assert.deepEqual(speechRangesFromSilences([], 2), [[0, 2]]);
  assert.deepEqual(speechRangesFromSilences([[0, 2]], 2), []);
});

test(
  'speech frames follow synthetic tone bursts within two frames, offset by atFrame',
  { skip: mediaToolsMissing },
  async () => {
    const directory = await mkdtemp(path.join(tmpdir(), 'pv-speech-'));
    try {
      const wav = path.join(directory, 'read.wav');
      const bursts = [
        [0.5, 1.5],
        [2.2, 3.4],
        [4.5, 5.1],
      ] as const;
      writeBurstWav(wav, bursts, 6);
      const fps = 30;
      const atFrame = 15;
      const frames = detectSpeechFrames(wav, {
        fps,
        atFrame,
        totalFrames: 600,
      });
      assert.equal(frames.length, bursts.length);
      bursts.forEach(([start, end], index) => {
        const [from, to] = frames[index]!;
        assert.ok(
          Math.abs(from - (atFrame + start * fps)) <= 2,
          `burst ${index} starts at ${from}`,
        );
        assert.ok(
          Math.abs(to - (atFrame + end * fps)) <= 2,
          `burst ${index} ends at ${to}`,
        );
      });

      // The ranges are clamped to the composition length.
      const clamped = detectSpeechFrames(wav, {
        fps,
        atFrame,
        totalFrames: 60,
      });
      assert.ok(clamped.every(([, to]) => to <= 60));
      assert.equal(clamped.at(-1)?.[1], 60);
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  },
);
