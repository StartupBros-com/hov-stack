import { parseArgs } from 'node:util';

import { fetchOpenverseMusic } from '../music-fetch';
import { createOpenverseClient } from '../openverse';

const HELP = `Download one Openverse track and record its licence.

Usage:
  pnpm music:fetch --id <openverse id> --out-dir <dir> [--force]

Flags:
  --id       The id from pnpm music:search.
  --out-dir  Where music.<ext> and music.licence.json are written.
  --force    Replace existing files in the out-dir.

The licence is re-checked on the track's own record: only CC0, public domain and
CC BY are accepted. The download is capped at 60 MB, must be audio and must have
an audio stream. mp3, wav and m4a are kept as they are; other formats (ogg, flac)
are converted to 48 kHz stereo WAV. For CC BY the licence file holds the credit
line to paste into the video description. Writes local files only.
Next: add the track to the plan with its licence path, then pnpm recorded:prepare.
`;

async function main() {
  const { values } = parseArgs({
    options: {
      force: { type: 'boolean', default: false },
      help: { type: 'boolean', default: false, short: 'h' },
      id: { type: 'string' },
      'out-dir': { type: 'string' },
    },
    strict: true,
  });

  if (values.help) {
    process.stdout.write(HELP);
    return;
  }
  if (!values.id || !values['out-dir']) {
    throw new Error('--id and --out-dir are required');
  }
  const result = await fetchOpenverseMusic(
    { id: values.id, outDirectory: values['out-dir'], force: values.force },
    { client: createOpenverseClient() },
  );
  process.stdout.write(`${JSON.stringify(result)}\n`);
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${message}\n`);
  process.exitCode = 1;
});
