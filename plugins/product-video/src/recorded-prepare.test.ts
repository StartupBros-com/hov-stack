import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { access, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import { parseMusicLicence } from './music-licence';
import { writeMusicLicenceFile } from './music-licence-files';
import { getRecordedFileSha256, getRecordedRunPaths } from './recorded-files';
import {
  assertAudioFitsTimeline,
  prepareRecordedPlan,
  assertSceneWindowsInsideSources,
  buildSourceNormalizationArguments,
  resolvePlanAudioTrack,
  resolvePlanScenes,
} from './recorded-prepare';
import {
  parseRecordedPlan,
  parseRecordedResolvedManifest,
} from './recorded-contracts';
import {
  sampleManifestJson,
  samplePlan,
  samplePlanJson,
  mediaToolsMissing,
} from './recorded-test-support';

test('source normalization produces constant-frame-rate H264 yuv420p without audio', () => {
  const arguments_ = buildSourceNormalizationArguments({
    fps: 30,
    inputPath: '/in/clip.webm',
    outputPath: '/out/source-a.mp4',
  });
  const joined = arguments_.join(' ');
  assert.match(joined, /-i \/in\/clip\.webm/);
  assert.ok(arguments_.includes('-an'));
  assert.match(joined, /-fps_mode cfr/);
  assert.match(joined, /-c:v libx264/);
  assert.match(joined, /-crf 12/);
  assert.match(joined, /-movflags \+faststart/);
  assert.match(joined, /-video_track_timescale 30000/);
  const filter = arguments_[arguments_.indexOf('-vf') + 1]!;
  assert.match(filter, /fps=30/);
  assert.match(filter, /format=yuv420p/);
  assert.match(filter, /setpts=PTS-STARTPTS/);
  // yuv420p needs even dimensions and the composition assumes square pixels.
  assert.match(filter, /trunc\(iw\/2\)\*2:trunc\(ih\/2\)\*2/);
  assert.match(filter, /setsar=1/);
  assert.equal(arguments_.at(-1), '/out/source-a.mp4');
  assert.ok(arguments_.includes('-n'), 'never overwrites');
  assert.match(
    buildSourceNormalizationArguments({
      fps: 24,
      inputPath: 'a.mov',
      outputPath: 'b.mp4',
    }).join(' '),
    /-video_track_timescale 24000/,
  );
});

test('plan scenes resolve to frames, start frames and optional fields', () => {
  const scenes = resolvePlanScenes(samplePlan());
  const wide = scenes.find((scene) => scene.id === 'wide');
  assert.ok(wide && wide.kind === 'clip');
  assert.equal(wide.fromFrame, 150);
  assert.equal(wide.durationFrames, 60);
  assert.deepEqual(wide.primary, {
    source: 'alpha',
    startFrame: 60,
    playbackRate: 4,
  });
  assert.equal(wide.secondary, undefined);
  assert.equal(wide.heading, 'Full frame');

  const pair = scenes.find((scene) => scene.id === 'pair');
  assert.ok(pair && pair.kind === 'clip');
  assert.deepEqual(pair.secondary, {
    source: 'beta',
    startFrame: 30,
    playbackRate: 1,
  });
  assert.equal('heading' in pair, false);

  const title = scenes[0];
  assert.ok(title && title.kind === 'card');
  assert.equal(title.eyebrow, 'Synthetic smoke run with generated media');
  assert.deepEqual(title.lines, []);
  const close = scenes.at(-1);
  assert.ok(close && close.kind === 'card');
  assert.equal('eyebrow' in close, false);
});

test('source windows are checked in frames against the probed frame count', () => {
  const scenes = resolvePlanScenes(samplePlan());
  const sources = [
    { id: 'alpha', frameCount: 360, durationMs: 12_000 },
    { id: 'beta', frameCount: 360, durationMs: 12_000 },
  ];
  assert.doesNotThrow(() => assertSceneWindowsInsideSources(scenes, sources));

  // "wide" reads source frames 60..296 at rate 4.
  assert.throws(
    () =>
      assertSceneWindowsInsideSources(scenes, [
        { id: 'alpha', frameCount: 296, durationMs: 9_867 },
        sources[1]!,
      ]),
    /scenes\.2\.primary.*source frame 296.*"alpha" has 296 frames/,
  );
  assert.doesNotThrow(() =>
    assertSceneWindowsInsideSources(scenes, [
      { id: 'alpha', frameCount: 297, durationMs: 9_900 },
      sources[1]!,
    ]),
  );
  // The secondary of the split scene is checked as well: it reads beta frames 30..119.
  assert.throws(
    () =>
      assertSceneWindowsInsideSources(scenes, [
        sources[0]!,
        { id: 'beta', frameCount: 119, durationMs: 3_967 },
      ]),
    /scenes\.3\.secondary.*"beta" has 119 frames/,
  );
  assert.throws(
    () => assertSceneWindowsInsideSources(scenes, [sources[0]!]),
    /unknown source "beta"/,
  );
});

test('audio that would be clipped is refused, one frame of slack is allowed', () => {
  // 12 s of video at 30 fps.
  const track = (atFrame: number, durationMs: number) => [
    { id: 'tone', atFrame, durationMs },
  ];
  assert.doesNotThrow(() => assertAudioFitsTimeline(track(30, 1_500), 360, 30));
  assert.doesNotThrow(() =>
    assertAudioFitsTimeline(track(330, 1_000), 360, 30),
  );
  assert.doesNotThrow(() =>
    assertAudioFitsTimeline(track(330, 1_033), 360, 30),
  );
  assert.throws(
    () => assertAudioFitsTimeline(track(330, 1_100), 360, 30),
    /audio\.0\.atMs.*refusing to clip/,
  );
  assert.throws(
    () => assertAudioFitsTimeline(track(0, 13_000), 360, 30),
    /refusing to clip/,
  );
});

test('an audio role passes from the plan into the resolved manifest', () => {
  const planJson = samplePlanJson() as { audio: Record<string, unknown>[] };
  planJson.audio[0]!.role = 'effect';
  const plan = parseRecordedPlan(planJson);
  const track = plan.audio[0]!;
  assert.equal(track.role, 'effect');
  const resolved = resolvePlanAudioTrack({
    runId: plan.runId,
    fps: 30,
    track,
    sha256: 'f'.repeat(64),
    durationMs: 1_500,
  });
  assert.equal(resolved.role, 'effect');
  assert.equal(resolved.atFrame, 30);

  const manifest = sampleManifestJson() as { audio: Record<string, unknown>[] };
  manifest.audio[0] = { ...resolved };
  assert.equal(
    parseRecordedResolvedManifest(manifest).audio[0]?.role,
    'effect',
  );
});

test('plans and manifests without an audio role stay valid and gain none', () => {
  const plan = samplePlan();
  assert.equal(plan.audio[0]?.role, undefined);
  const resolved = resolvePlanAudioTrack({
    runId: plan.runId,
    fps: 30,
    track: plan.audio[0]!,
    sha256: 'f'.repeat(64),
    durationMs: 1_500,
  });
  assert.equal('role' in resolved, false);
  assert.equal(
    parseRecordedResolvedManifest(sampleManifestJson()).audio[0]?.role,
    undefined,
  );

  const planJson = samplePlanJson() as { audio: Record<string, unknown>[] };
  planJson.audio[0]!.role = 'voiceover';
  assert.throws(() => parseRecordedPlan(planJson), /role/);
});

// The music-track tests below run prepare end to end on media synthesised with ffmpeg.

function ffmpeg(args: string[]) {
  const result = spawnSync('ffmpeg', ['-v', 'error', '-y', ...args], {
    encoding: 'utf8',
  });
  assert.equal(result.status, 0, result.stderr);
}

/**
 * The render's bed fades at 30 fps, written out here rather than taken from
 * the code under test: 500 ms in and 1500 ms out, shrunk together so they
 * take at most a quarter of a bed shorter than 8 s.
 */
function renderFades(durationMs: number) {
  const frames = Math.round((durationMs * 30) / 1_000);
  const scale = Math.min(1, frames / 4 / 60);
  const lastSeconds = (frames - 1) / 30;
  return `volume='min(1,t/${0.5 * scale})*max(0,min(1,(${lastSeconds}-t)/${1.5 * scale}))':eval=frame`;
}

/** Measure what a normalised WAV actually plays at, independent of the code under test. */
function measure(filePath: string, filter?: string) {
  const chain = filter ? `${filter},ebur128=peak=true` : 'ebur128=peak=true';
  const result = spawnSync(
    'ffmpeg',
    ['-nostats', '-i', filePath, '-af', chain, '-f', 'null', '-'],
    { encoding: 'utf8' },
  );
  assert.equal(result.status, 0, result.stderr);
  const summary = result.stderr.slice(result.stderr.lastIndexOf('Summary:'));
  const loudness = /I:\s+(-?[\d.]+) LUFS/.exec(summary);
  const peak = /Peak:\s+(-?[\d.]+) dBFS/.exec(summary);
  assert.ok(loudness && peak, summary);
  return { lufs: Number(loudness[1]), truePeakDb: Number(peak[1]) };
}

type MusicFixture = {
  directory: string;
  runId: string;
  planPath: string;
  cleanup: () => Promise<void>;
};

/**
 * A 3 s plan (one clip scene) with a narration of two tone bursts and, when
 * asked, an 8 s music bed, all written to a temporary directory. The run
 * directory the prepare step creates is removed by `cleanup`.
 */
async function createMusicFixture({
  music,
  narrationSeconds = 3,
  sceneMs = 3_000,
  licenceFor,
}: {
  music: boolean;
  narrationSeconds?: number;
  sceneMs?: number;
  /** Audio file the licence record claims to cover (default: the music file). */
  licenceFor?: 'other';
}): Promise<MusicFixture> {
  const directory = await mkdtemp(path.join(tmpdir(), 'pv-music-'));
  const runId = `unit-music-${randomUUID().slice(0, 8)}`;
  ffmpeg([
    '-f',
    'lavfi',
    '-i',
    'testsrc2=s=320x180:r=30:d=4',
    '-an',
    '-c:v',
    'libx264',
    '-pix_fmt',
    'yuv420p',
    path.join(directory, 'source.mp4'),
  ]);
  const gate = 'between(t,0.5,1.2)+between(t,1.8,2.6)';
  ffmpeg([
    '-f',
    'lavfi',
    '-i',
    `sine=f=440:r=48000:d=${narrationSeconds}`,
    '-af',
    `volume='0.5*(${gate})':eval=frame,aformat=channel_layouts=stereo`,
    '-c:a',
    'pcm_s16le',
    path.join(directory, 'narration.wav'),
  ]);
  const audio: Record<string, unknown>[] = [
    {
      id: 'narration',
      path: 'narration.wav',
      atMs: 0,
      volume: 1,
      role: 'narration',
    },
  ];
  if (music) {
    ffmpeg([
      '-f',
      'lavfi',
      '-i',
      'anoisesrc=d=8:c=pink:r=44100:a=0.3',
      '-ac',
      '2',
      '-c:a',
      'libmp3lame',
      '-b:a',
      '128k',
      path.join(directory, 'bed.mp3'),
    ]);
    const covered = licenceFor === 'other' ? 'narration.wav' : 'bed.mp3';
    await writeMusicLicenceFile(
      path.join(directory, 'bed.licence.json'),
      parseMusicLicence({
        schemaVersion: 1,
        kind: 'music-licence',
        sha256: await getRecordedFileSha256(path.join(directory, covered)),
        source: 'supplied',
        licence: 'supplied',
        title: 'Synthetic bed',
        obtainedAt: '2026-12-01T10:00:00.000Z',
        statement: 'Generated for this test from noise; no third-party work.',
      }),
    );
    audio.push({
      id: 'bed',
      path: 'bed.mp3',
      atMs: 0,
      volume: 0.5,
      role: 'music',
      licence: 'bed.licence.json',
    });
  }
  const base = samplePlanJson() as Record<string, unknown>;
  const planJson = {
    schemaVersion: 1,
    kind: 'recorded-plan',
    runId,
    canvas: base.canvas,
    theme: base.theme,
    sources: [{ id: 'alpha', path: 'source.mp4' }],
    audio,
    scenes: [
      {
        kind: 'clip',
        id: 'only',
        layout: 'full',
        durationMs: sceneMs,
        primary: { source: 'alpha', startMs: 0, playbackRate: 1 },
      },
    ],
  };
  const planPath = path.join(directory, 'plan.json');
  await writeFile(planPath, JSON.stringify(planJson));
  return {
    directory,
    runId,
    planPath,
    cleanup: async () => {
      await rm(directory, { recursive: true, force: true });
      await rm(getRecordedRunPaths(runId).runDirectory, {
        recursive: true,
        force: true,
      });
    },
  };
}

test(
  'a music bed longer than the video is trimmed, levelled, and the narration speech is recorded',
  { skip: mediaToolsMissing },
  async () => {
    const fixture = await createMusicFixture({ music: true });
    try {
      const prepared = await prepareRecordedPlan(fixture.planPath);
      const bed = prepared.manifest.audio.find((track) => track.id === 'bed');
      const narration = prepared.manifest.audio.find(
        (track) => track.id === 'narration',
      );
      assert.ok(bed && narration);

      // The 8 s file was cut to the 3 s the video has left.
      assert.ok(
        Math.abs(bed.durationMs - 3_000) <= 34,
        `bed is ${bed.durationMs} ms`,
      );
      assert.equal(bed.role, 'music');
      assert.equal(bed.duckDb, 15);
      assert.equal(bed.licence?.title, 'Synthetic bed');
      assert.equal(bed.licence?.source, 'supplied');

      // Measured by an independent pass on the WAV the render will play,
      // through the render's fades.
      const run = getRecordedRunPaths(fixture.runId).runDirectory;
      const played = measure(
        path.join(run, 'audio-bed.wav'),
        renderFades(bed.durationMs),
      );
      assert.ok(
        Math.abs(played.lufs - -16) <= 0.5,
        `music plays at ${played.lufs} LUFS`,
      );
      const flat = measure(path.join(run, 'audio-bed.wav'));
      assert.ok(flat.truePeakDb <= -2 + 0.1, `peak ${flat.truePeakDb} dBFS`);
      assert.ok(
        bed.loudnessLufs !== undefined &&
          Math.abs(bed.loudnessLufs - played.lufs) <= 0.5,
      );
      assert.equal(
        bed.sha256,
        await getRecordedFileSha256(path.join(run, 'audio-bed.wav')),
      );

      // Speech frames follow the two bursts (0.5-1.2 s and 1.8-2.6 s at 30 fps).
      const frames = narration.speechFrames;
      assert.ok(frames && frames.length === 2, JSON.stringify(frames));
      const expected = [
        [15, 36],
        [54, 78],
      ];
      expected.forEach(([from, to], index) => {
        const [gotFrom, gotTo] = frames[index]!;
        assert.ok(Math.abs(gotFrom - from!) <= 2, `from ${gotFrom}`);
        assert.ok(Math.abs(gotTo - to!) <= 2, `to ${gotTo}`);
      });
      assert.equal(bed.speechFrames, undefined);
    } finally {
      await fixture.cleanup();
    }
  },
);

for (const seconds of [1, 2]) {
  test(
    `a ${seconds} s cut still plays its bed at the target level`,
    { skip: mediaToolsMissing },
    async () => {
      // With fixed 500 ms and 1500 ms fades the bed is nearly all fade here
      // (2 s: 4 LU short; 1 s: 7.7 LU short even after levelling).
      const fixture = await createMusicFixture({
        music: true,
        narrationSeconds: seconds,
        sceneMs: seconds * 1_000,
      });
      try {
        const prepared = await prepareRecordedPlan(fixture.planPath);
        const bed = prepared.manifest.audio.find((track) => track.id === 'bed');
        assert.ok(bed);
        const wav = path.join(
          getRecordedRunPaths(fixture.runId).runDirectory,
          'audio-bed.wav',
        );
        const played = measure(wav, renderFades(bed.durationMs));
        assert.ok(
          Math.abs(played.lufs - -16) <= 0.5,
          `music plays at ${played.lufs} LUFS`,
        );
        const flat = measure(wav);
        assert.ok(flat.truePeakDb <= -2 + 0.1, `peak ${flat.truePeakDb} dBFS`);
        assert.ok(
          bed.loudnessLufs !== undefined &&
            Math.abs(bed.loudnessLufs - played.lufs) <= 0.5,
          `recorded ${bed.loudnessLufs}, played ${played.lufs}`,
        );
      } finally {
        await fixture.cleanup();
      }
    },
  );
}

test(
  'without a music track no speech frames are computed',
  { skip: mediaToolsMissing },
  async () => {
    const fixture = await createMusicFixture({ music: false });
    try {
      const prepared = await prepareRecordedPlan(fixture.planPath);
      assert.equal(prepared.manifest.audio[0]?.speechFrames, undefined);
      assert.equal(prepared.manifest.audio[0]?.licence, undefined);
      assert.equal(prepared.manifest.audio[0]?.duckDb, undefined);
    } finally {
      await fixture.cleanup();
    }
  },
);

test(
  'a licence record written for other audio is refused and leaves no run behind',
  { skip: mediaToolsMissing },
  async () => {
    const fixture = await createMusicFixture({
      music: true,
      licenceFor: 'other',
    });
    try {
      await assert.rejects(
        () => prepareRecordedPlan(fixture.planPath),
        /audio\.1\.licence: the licence record belongs to another file/,
      );
      await assert.rejects(() =>
        access(getRecordedRunPaths(fixture.runId).runDirectory),
      );
    } finally {
      await fixture.cleanup();
    }
  },
);

test(
  'only music is trimmed: a narration longer than the video is still refused',
  { skip: mediaToolsMissing },
  async () => {
    const fixture = await createMusicFixture({
      music: false,
      narrationSeconds: 6,
    });
    try {
      await assert.rejects(
        () => prepareRecordedPlan(fixture.planPath),
        /audio\.0\.atMs.*refusing to clip/,
      );
    } finally {
      await fixture.cleanup();
    }
  },
);

test(
  'a music track whose licence file is missing is refused before any media work',
  { skip: mediaToolsMissing },
  async () => {
    const fixture = await createMusicFixture({ music: true });
    try {
      await rm(path.join(fixture.directory, 'bed.licence.json'));
      await assert.rejects(
        () => prepareRecordedPlan(fixture.planPath),
        /audio\.1\.licence/,
      );
    } finally {
      await fixture.cleanup();
    }
  },
);
