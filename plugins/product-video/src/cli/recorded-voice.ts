import { parseArgs } from 'node:util';

import {
  createElevenLabsClient,
  defaultNarrationModel,
  loadApiKeyFromEnv,
} from '../elevenlabs';
import { voiceRecordedPlan } from '../recorded-voice';

const HELP = `Voice a RecordedTour plan with one continuous ElevenLabs read.

Usage:
  pnpm recorded:voice \\
    --plan <plan.json> --script <narration.json> --voice <voice-id> \\
    --out-dir <dir> [--model ${defaultNarrationModel}] [--pad-ms 900] \\
    [--min-caption-ms 1200] [--fresh] [--allow-overlap]

Flags:
  --plan            The authored RecordedTour plan (no audio track with id "narration").
  --script          narration.json: { "schemaVersion": 1, "kind": "recorded-narration",
                    "parts": [{ "scene", "text", "captions"?, "padMs"? }] }. One part per
                    narrated scene, in the plan's scene order. Captions are verbatim lines
                    of the part's text and go on clip scenes only.
  --voice           The ElevenLabs voice id (list yours with pnpm voice:list).
  --out-dir         Where the read, clips, narration.wav, the voiced plan.json and
                    timing.json are written.
  --model           The ElevenLabs model (default ${defaultNarrationModel}).
  --pad-ms          Pause kept after each part's speech, 0 to 10000 (default 900); a part's
                    own padMs overrides it.
  --min-caption-ms  Refuse a caption line shown for less than this (default 1200).
  --fresh           Pay for a new read even when the saved one matches the request.
  --allow-overlap   Record, instead of refusing, a lengthened clip that now reads footage
                    another clip already shows.

The whole text is read once with character timestamps, loudness-normalized once to
-16 LUFS, and cut into one clip per scene at the midpoints between scenes' speech. Scenes
only grow, to fit their speech plus the pause. A saved read in <out-dir>/read is reused,
with no network call and no key, when it matches the request.

Needs ELEVENLABS_API_KEY for a new read. ElevenLabs is the only voice source: the command
never falls back to an operating-system voice. It writes local files only and never
uploads or publishes. Next: pnpm recorded:prepare --plan <out-dir>/plan.json
`;

async function main() {
  const { values } = parseArgs({
    options: {
      'allow-overlap': { type: 'boolean', default: false },
      fresh: { type: 'boolean', default: false },
      help: { type: 'boolean', default: false, short: 'h' },
      'min-caption-ms': { type: 'string' },
      model: { type: 'string' },
      'out-dir': { type: 'string' },
      'pad-ms': { type: 'string' },
      plan: { type: 'string' },
      script: { type: 'string' },
      voice: { type: 'string' },
    },
    strict: true,
  });

  if (values.help) {
    process.stdout.write(HELP);
    return;
  }
  if (!values.plan || !values.script || !values.voice || !values['out-dir']) {
    throw new Error('--plan, --script, --voice, and --out-dir are required');
  }
  const padMs = Number(values['pad-ms'] ?? 900);
  if (!Number.isInteger(padMs) || padMs < 0 || padMs > 10_000) {
    throw new Error('--pad-ms must be an integer from 0 to 10000');
  }
  const minCaptionMs = Number(values['min-caption-ms'] ?? 1_200);
  if (!Number.isInteger(minCaptionMs) || minCaptionMs < 0) {
    throw new Error('--min-caption-ms must be a non-negative integer');
  }

  const result = await voiceRecordedPlan(
    {
      planPath: values.plan,
      scriptPath: values.script,
      voiceId: values.voice,
      outDirectory: values['out-dir'],
      modelId: values.model ?? defaultNarrationModel,
      padMs,
      minCaptionMs,
      fresh: values.fresh,
      allowOverlap: values['allow-overlap'],
    },
    {
      createClient: () =>
        createElevenLabsClient({ apiKey: loadApiKeyFromEnv() }),
    },
  );
  process.stdout.write(
    `${JSON.stringify({
      planPath: result.planPath,
      narrationPath: result.narrationPath,
      totalMs: result.totalMs,
      scenesLengthened: result.scenesLengthened,
      read: result.read,
      charactersCharged: result.charactersCharged,
    })}\n`,
  );
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${message}\n`);
  process.exitCode = 1;
});
