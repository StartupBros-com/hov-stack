import { parseArgs } from 'node:util';

import {
  createElevenLabsClient,
  defaultMusicModel,
  loadApiKeyFromEnv,
} from '../elevenlabs';
import { elevenLabsMusicTermsUrl } from '../music-licence';
import {
  generateMusic,
  maxMusicLengthMs,
  minMusicLengthMs,
} from '../music-generate';

const HELP = `Generate an instrumental music bed with ElevenLabs Music.

Usage:
  pnpm music:generate \\
    --prompt <text> --length-ms <${minMusicLengthMs}..${maxMusicLengthMs}> --out-dir <dir> \\
    [--model ${defaultMusicModel}] [--fresh]

Flags:
  --prompt     What the music should sound like: mood, instruments, tempo.
  --length-ms  Length in milliseconds, ${minMusicLengthMs} to ${maxMusicLengthMs}. Ask for at least
               as long as the voiced cut; prepare trims the end and fades it.
  --out-dir    Where music.mp3, music.licence.json and request.json are written.
  --model      The ElevenLabs music model (default ${defaultMusicModel}).
  --fresh      Generate again even when the saved generation matches the request.

Instrumental only. Prompts must not name artists, bands, songs, albums, labels or
lyrics; such a prompt is refused and the refusal carries a suggested prompt. Nothing is
retried automatically. Each new generation uses your plan's music allowance. Music needs
a paid ElevenLabs plan, and what you may do with the result depends on that plan: check
the terms for your plan before you publish (${elevenLabsMusicTermsUrl}).

A saved generation in <out-dir> is reused, with no network call and no key, when
request.json matches. Needs ELEVENLABS_API_KEY for a new one. The licence record is
written next to the audio; list it in the plan's music track as "licence".
`;

async function main() {
  const { values } = parseArgs({
    options: {
      fresh: { type: 'boolean', default: false },
      help: { type: 'boolean', default: false, short: 'h' },
      'length-ms': { type: 'string' },
      model: { type: 'string' },
      'out-dir': { type: 'string' },
      prompt: { type: 'string' },
    },
    strict: true,
  });

  if (values.help) {
    process.stdout.write(HELP);
    return;
  }
  if (!values.prompt || !values['length-ms'] || !values['out-dir']) {
    throw new Error('--prompt, --length-ms, and --out-dir are required');
  }
  const lengthText = values['length-ms'].trim();
  const musicLengthMs = /^\d+$/u.test(lengthText) ? Number(lengthText) : NaN;
  if (
    !Number.isInteger(musicLengthMs) ||
    musicLengthMs < minMusicLengthMs ||
    musicLengthMs > maxMusicLengthMs
  ) {
    throw new Error(
      `--length-ms must be an integer from ${minMusicLengthMs} to ${maxMusicLengthMs}`,
    );
  }

  const result = await generateMusic(
    {
      prompt: values.prompt,
      musicLengthMs,
      outDirectory: values['out-dir'],
      modelId: values.model ?? defaultMusicModel,
      fresh: values.fresh,
    },
    {
      createClient: () =>
        createElevenLabsClient({ apiKey: loadApiKeyFromEnv() }),
    },
  );
  process.stdout.write(`${JSON.stringify(result)}\n`);
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${message}\n`);
  process.exitCode = 1;
});
