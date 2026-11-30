import { spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { copyFile, mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { parseArgs } from 'node:util';

import { isCommandAvailable } from '../command-availability';
import { packageRoot } from '../files';
import { runNarratedCommand as run } from '../narrated-command';
import { ensureSafeDirectory } from '../narrated-files';
import { buildReadRequest } from '../recorded-voice';
import { getRecordedRenderPaths } from '../recorded-files';
import {
  buildFakeAlignment,
  buildSmokeNarration,
  buildSmokeVoicePlan,
  burstToneExpression,
  smokeBursts,
  smokeModelId,
  smokePadMs,
  smokeReadSeconds,
  smokeVoiceId,
} from '../recorded-voice-fixture';
import { firstAvailableBrowser } from '../rendering';

const HELP = `Run the offline RecordedTour narration smoke path.

Usage:
  pnpm recorded:voice-smoke

No network and no key. In a fresh directory under out/recorded-voice-smoke/ it generates a
neutral test-pattern clip, a plan (a card and two clips, plus a quiet synthesized sound
effect), a narration script, and a fake saved read made of tone bursts at known times with a
matching alignment. Then it runs recorded:voice (which must reuse the saved read), checks
that scenes grew, the sound effect moved with its scene and captions sit on the source clock,
and prepares, renders and verifies the voiced plan; verification must pass with the
narration loudness row inside its bounds. Two negative controls follow: the same plan with
the narration muted must fail verification as too quiet, and a plan whose second clip
starts where the first ends must be refused as playing footage twice, and accepted with
--allow-overlap. Missing FFmpeg or a Chrome-compatible browser is a non-pass.
`;

const sandboxEnvironment = { ...process.env };
delete sandboxEnvironment.ELEVENLABS_API_KEY;

type CliResult = { status: number | null; stdout: string; stderr: string };

function runCli(scriptName: string, arguments_: string[]): CliResult {
  const result = spawnSync(
    path.join(packageRoot, 'node_modules', '.bin', 'tsx'),
    [path.join(packageRoot, 'src', 'cli', scriptName), ...arguments_],
    {
      cwd: packageRoot,
      encoding: 'utf8',
      env: sandboxEnvironment,
      maxBuffer: 50 * 1024 * 1024,
      timeout: 20 * 60 * 1_000,
    },
  );
  return {
    status: result.status,
    stdout: result.stdout,
    stderr: result.stderr,
  };
}

function runCliOrThrow(scriptName: string, arguments_: string[]) {
  const result = runCli(scriptName, arguments_);
  if (result.status !== 0) {
    throw new Error(
      `${scriptName} exited unsuccessfully: ${result.stderr.trim().slice(-600)}`,
    );
  }
  return result.stdout;
}

function check(condition: unknown, message: string): asserts condition {
  if (!condition) {
    throw new Error(`Voice smoke check failed: ${message}`);
  }
}

type VoicedTiming = {
  scenes: {
    id: string;
    beforeMs: number;
    afterMs: number;
    captionStartsMs: number[];
  }[];
  audioShifts: { id: string; beforeMs: number; afterMs: number }[];
  overlaps: unknown[];
  read: string;
};

async function readJson<T>(filePath: string) {
  return JSON.parse(await readFile(filePath, 'utf8')) as T;
}

function parseLoudnessRow(report: string) {
  const match =
    /\| Narration loudness \| (-?[\d.]+) LUFS integrated, (-?[\d.]+) dBTP true peak/u.exec(
      report,
    );
  check(match, 'VERIFY.md has no numeric Narration loudness row');
  return { integratedLufs: Number(match[1]), truePeakDb: Number(match[2]) };
}

/** Fake saved read for a plan directory: tone bursts, their alignment, and the matching request. */
async function writeFakeRead(readDirectory: string) {
  await mkdir(readDirectory, { recursive: true });
  const narration = buildSmokeNarration();
  const request = buildReadRequest({
    voiceId: smokeVoiceId,
    modelId: smokeModelId,
    narration,
  });
  const alignment = buildFakeAlignment(
    narration.parts.map((part) => {
      const burst = smokeBursts.find((entry) => entry.scene === part.scene)!;
      return { text: part.text, startS: burst.startS, endS: burst.endS };
    }),
  );
  run('ffmpeg', [
    '-hide_banner',
    '-loglevel',
    'error',
    '-f',
    'lavfi',
    '-i',
    `aevalsrc='${burstToneExpression(smokeBursts)}':s=44100:d=${smokeReadSeconds}`,
    '-c:a',
    'libmp3lame',
    '-b:a',
    '192k',
    '-y',
    path.join(readDirectory, 'narration.mp3'),
  ]);
  await writeFile(
    path.join(readDirectory, 'alignment.json'),
    `${JSON.stringify(alignment)}\n`,
  );
  await writeFile(
    path.join(readDirectory, 'request.json'),
    `${JSON.stringify(request, null, 2)}\n`,
  );
}

async function main() {
  const { values } = parseArgs({
    options: { help: { type: 'boolean', default: false, short: 'h' } },
    strict: true,
  });
  if (values.help) {
    process.stdout.write(HELP);
    return;
  }

  const missing = ['ffmpeg', 'ffprobe'].filter(
    (command) => !isCommandAvailable(command, ['-version']),
  );
  if (missing.length > 0) {
    throw new Error(
      `Voice smoke prerequisite unavailable: ${missing.join(', ')} (non-pass)`,
    );
  }
  const browserExecutable = await firstAvailableBrowser(undefined);

  const id = randomUUID().slice(0, 8);
  const runId = `voice-smoke-${id}`;
  const mutedRunId = `${runId}-muted`;
  await ensureSafeDirectory(path.join(packageRoot, 'out'), 0o700);
  const root = path.join(packageRoot, 'out', 'recorded-voice-smoke');
  await ensureSafeDirectory(root, 0o700);
  const directory = path.join(root, runId);
  await mkdir(directory, { mode: 0o700 });

  // Inputs: a neutral moving test pattern and a short, quiet synthesized tick.
  run('ffmpeg', [
    '-hide_banner',
    '-loglevel',
    'error',
    '-f',
    'lavfi',
    '-i',
    'testsrc2=s=1280x720:r=30:d=12',
    '-an',
    '-c:v',
    'libx264',
    '-pix_fmt',
    'yuv420p',
    '-crf',
    '16',
    '-y',
    path.join(directory, 'source.mp4'),
  ]);
  run('ffmpeg', [
    '-hide_banner',
    '-loglevel',
    'error',
    '-f',
    'lavfi',
    '-i',
    'sine=frequency=1000:sample_rate=48000:duration=0.15,volume=-12dB',
    '-ac',
    '2',
    '-c:a',
    'pcm_s16le',
    '-y',
    path.join(directory, 'tick.wav'),
  ]);
  const planPath = path.join(directory, 'plan.json');
  await writeFile(
    planPath,
    `${JSON.stringify(buildSmokeVoicePlan({ runId }), null, 2)}\n`,
  );
  const scriptPath = path.join(directory, 'narration.json');
  await writeFile(
    scriptPath,
    `${JSON.stringify(buildSmokeNarration(), null, 2)}\n`,
  );
  const voicedDirectory = path.join(directory, 'voiced');
  await writeFakeRead(path.join(voicedDirectory, 'read'));

  const voiceArguments = (plan: string, script: string, outDir: string) => [
    '--plan',
    plan,
    '--script',
    script,
    '--voice',
    smokeVoiceId,
    '--model',
    smokeModelId,
    '--pad-ms',
    String(smokePadMs),
    '--out-dir',
    outDir,
  ];

  // 1. The voiced plan, from the saved read, with no key in the environment.
  const voiceResult = JSON.parse(
    runCliOrThrow(
      'recorded-voice.ts',
      voiceArguments(planPath, scriptPath, voicedDirectory),
    ),
  ) as { read: string; scenesLengthened: number; totalMs: number };
  check(voiceResult.read === 'reused', 'the saved read was not reused');
  check(voiceResult.scenesLengthened >= 1, 'no scene was lengthened');

  const timing = await readJson<VoicedTiming>(
    path.join(voicedDirectory, 'timing.json'),
  );
  const sceneOf = (sceneId: string) => {
    const scene = timing.scenes.find((entry) => entry.id === sceneId);
    check(scene, `timing.json has no scene ${sceneId}`);
    return scene;
  };
  const secondLook = sceneOf('second-look');
  const growthBefore = timing.scenes
    .slice(0, timing.scenes.indexOf(secondLook))
    .reduce((sum, scene) => sum + (scene.afterMs - scene.beforeMs), 0);
  const tick = timing.audioShifts.find((shift) => shift.id === 'tick');
  check(tick, 'timing.json has no shift for the sound effect');
  check(growthBefore > 0, 'no scene before the sound effect grew');
  check(
    tick.afterMs - tick.beforeMs === growthBefore,
    `the sound effect moved ${tick.afterMs - tick.beforeMs} ms, expected ${growthBefore} ms`,
  );

  const voicedPlanPath = path.join(voicedDirectory, 'plan.json');
  const voicedPlan = await readJson<{
    audio: { id: string; atMs: number; role?: string }[];
    captions: { id: string; scene: string; startMs: number }[];
  }>(voicedPlanPath);
  check(
    voicedPlan.audio.some(
      (track) => track.id === 'narration' && track.role === 'narration',
    ),
    'the voiced plan has no narration track',
  );
  const firstLookCaptions = voicedPlan.captions.filter(
    (caption) => caption.scene === 'first-look',
  );
  const expectedStarts = sceneOf('first-look').captionStartsMs.map(
    (relMs) => 2_000 + relMs,
  );
  check(
    firstLookCaptions.length === 2 &&
      firstLookCaptions.every(
        (caption, index) => caption.startMs === expectedStarts[index],
      ),
    `captions are not on the source clock: ${JSON.stringify(firstLookCaptions)} vs ${JSON.stringify(expectedStarts)}`,
  );

  // 2. Prepare, render, verify: the loudness row must sit inside its bounds.
  const renderAndVerify = (planFile: string, id: string) => {
    const prepared = JSON.parse(
      runCliOrThrow('recorded-prepare.ts', ['--plan', planFile]),
    ) as { manifestPath: string };
    runCliOrThrow('recorded-render.ts', [
      '--manifest',
      prepared.manifestPath,
      '--browser-executable',
      browserExecutable,
      '--concurrency',
      '2',
    ]);
    const paths = getRecordedRenderPaths(id);
    const verify = runCli('recorded-verify.ts', [
      '--manifest',
      prepared.manifestPath,
      '--input',
      paths.outputPath,
      '--ocr',
      'auto',
    ]);
    return { verify, reportPath: paths.reportPath };
  };

  const voiced = renderAndVerify(voicedPlanPath, runId);
  check(
    voiced.verify.status === 0,
    `recorded:verify failed on the voiced plan: ${voiced.verify.stderr.trim().slice(-800)}`,
  );
  const loudness = parseLoudnessRow(await readFile(voiced.reportPath, 'utf8'));
  check(
    loudness.integratedLufs >= -17.5 &&
      loudness.integratedLufs <= -14.5 &&
      loudness.truePeakDb <= -1.0,
    `loudness ${JSON.stringify(loudness)} is outside the bounds`,
  );

  // 3. Negative control: the same plan with the narration muted must fail as too quiet.
  const muted = await readJson<{
    runId: string;
    audio: { id: string; volume: number }[];
  }>(voicedPlanPath);
  muted.runId = mutedRunId;
  for (const track of muted.audio) {
    if (track.id === 'narration') {
      track.volume = 0;
    }
  }
  const mutedPlanPath = path.join(voicedDirectory, 'plan-muted.json');
  await writeFile(mutedPlanPath, `${JSON.stringify(muted, null, 2)}\n`);
  const mutedOutcome = renderAndVerify(mutedPlanPath, mutedRunId);
  check(
    mutedOutcome.verify.status !== 0 &&
      /Narration loudness is too quiet/u.test(mutedOutcome.verify.stderr),
    `the muted control was not refused as too quiet: status ${mutedOutcome.verify.status}, ${mutedOutcome.verify.stderr.trim().slice(-400)}`,
  );
  const mutedMessage =
    /Narration loudness is too quiet[^\n]*/u.exec(
      mutedOutcome.verify.stderr,
    )?.[0] ?? '';

  // 4. Negative control: a second clip that starts where the first ends.
  const overlapDirectory = path.join(directory, 'overlap');
  await mkdir(overlapDirectory);
  await copyFile(
    path.join(directory, 'source.mp4'),
    path.join(overlapDirectory, 'source.mp4'),
  );
  await copyFile(
    path.join(directory, 'tick.wav'),
    path.join(overlapDirectory, 'tick.wav'),
  );
  const overlapPlanPath = path.join(overlapDirectory, 'plan.json');
  await writeFile(
    overlapPlanPath,
    `${JSON.stringify(buildSmokeVoicePlan({ runId: `${runId}-overlap`, secondStartMs: 4_500 }), null, 2)}\n`,
  );
  const overlapOut = path.join(overlapDirectory, 'voiced');
  await writeFakeRead(path.join(overlapOut, 'read'));
  const refused = runCli(
    'recorded-voice.ts',
    voiceArguments(overlapPlanPath, scriptPath, overlapOut),
  );
  check(
    refused.status !== 0 &&
      /the same footage would play twice/u.test(refused.stderr),
    `the overlapping plan was not refused: status ${refused.status}, ${refused.stderr.trim().slice(-400)}`,
  );
  const allowed = runCli('recorded-voice.ts', [
    ...voiceArguments(overlapPlanPath, scriptPath, overlapOut),
    '--allow-overlap',
  ]);
  check(
    allowed.status === 0,
    `--allow-overlap did not accept the plan: ${allowed.stderr.trim().slice(-400)}`,
  );
  const overlapTiming = await readJson<VoicedTiming>(
    path.join(overlapOut, 'timing.json'),
  );
  check(
    overlapTiming.overlaps.length >= 1,
    'timing.json did not record the allowed overlap',
  );

  process.stdout.write(
    `${JSON.stringify({
      status: 'passed',
      runId,
      read: voiceResult.read,
      scenesLengthened: voiceResult.scenesLengthened,
      totalMs: voiceResult.totalMs,
      soundEffectShiftMs: tick.afterMs - tick.beforeMs,
      captionStartsMs: expectedStarts,
      loudness,
      mutedControl: { verify: 'failed', message: mutedMessage },
      overlapControl: {
        refused: true,
        allowed: true,
        overlaps: overlapTiming.overlaps.length,
      },
      reportPath: voiced.reportPath,
    })}\n`,
  );
}

main().catch((error: unknown) => {
  const reason = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${reason}\n`);
  process.stdout.write(`${JSON.stringify({ reason, status: 'non-pass' })}\n`);
  process.exitCode = 1;
});
