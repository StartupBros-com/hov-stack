import { parseArgs } from 'node:util';

import { recordSuppliedMusic } from '../music-supplied';

const HELP = `Record the licence of a music track the operator supplied.

Usage:
  pnpm music:supplied --file <audio> --statement <text> \\
    [--title <text>] [--creator <text>] [--attribution <text>] \\
    [--licence-url <https url>] [--force]

Flags:
  --file         The audio file. It must have an audio stream.
  --statement    Where the file came from and why it may be used in this video.
  --title        The track's title (default: the file name without extension).
  --creator      The composer or artist.
  --attribution  A credit line for the video description, if the licence asks for one.
  --licence-url  The licence text or terms, an https URL.
  --force        Replace an existing licence file.

Writes <stem>.licence.json beside the file with the file's sha256. The record
says what you told us, not that it is true: product-video does not check rights.
`;

async function main() {
  const { values } = parseArgs({
    options: {
      attribution: { type: 'string' },
      creator: { type: 'string' },
      file: { type: 'string' },
      force: { type: 'boolean', default: false },
      help: { type: 'boolean', default: false, short: 'h' },
      'licence-url': { type: 'string' },
      statement: { type: 'string' },
      title: { type: 'string' },
    },
    strict: true,
  });

  if (values.help) {
    process.stdout.write(HELP);
    return;
  }
  if (!values.file || !values.statement) {
    throw new Error('--file and --statement are required');
  }
  const result = await recordSuppliedMusic({
    file: values.file,
    statement: values.statement,
    title: values.title,
    creator: values.creator,
    attribution: values.attribution,
    licenceUrl: values['licence-url'],
    force: values.force,
  });
  process.stdout.write(`${JSON.stringify(result)}\n`);
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${message}\n`);
  process.exitCode = 1;
});
