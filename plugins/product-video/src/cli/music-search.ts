import { parseArgs } from 'node:util';

import {
  createOpenverseClient,
  openverseMaxPageSize,
  searchOpenverseMusic,
} from '../openverse';

const HELP = `Search the Openverse royalty-free music index (one search per call).

Usage:
  pnpm music:search --query <text> [--min-seconds N] [--max-seconds N] [--limit 1..${openverseMaxPageSize}]

Flags:
  --query        What to look for, for example "calm ambient piano".
  --min-seconds  Drop tracks shorter than this.
  --max-seconds  Drop tracks longer than this.
  --limit        Results to ask for, 1 to ${openverseMaxPageSize} (default ${openverseMaxPageSize}).

Only CC0, public domain and CC BY tracks are listed. Share-alike, no-derivatives
and non-commercial tracks are dropped, as are tracks with no known duration.
creditRequired is true when the credit line must go in the video description.
Prints a JSON array. Next: pnpm music:fetch --id <id> --out-dir <dir>

No key is needed. Openverse limits anonymous use (100 searches a minute, 1000 a
day) and forbids scraping and bulk download: search once, pick one track.
`;

function numberFlag(name: string, value: string | undefined) {
  if (value === undefined) {
    return undefined;
  }
  const parsed = Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) {
    throw new Error(`--${name} must be a non-negative number`);
  }
  return parsed;
}

async function main() {
  const { values } = parseArgs({
    options: {
      help: { type: 'boolean', default: false, short: 'h' },
      limit: { type: 'string' },
      'max-seconds': { type: 'string' },
      'min-seconds': { type: 'string' },
      query: { type: 'string' },
    },
    strict: true,
  });

  if (values.help) {
    process.stdout.write(HELP);
    return;
  }
  if (!values.query) {
    throw new Error('--query is required');
  }
  const limit = Number(values.limit ?? openverseMaxPageSize);
  if (!Number.isInteger(limit) || limit < 1 || limit > openverseMaxPageSize) {
    throw new Error(
      `--limit must be an integer from 1 to ${openverseMaxPageSize}`,
    );
  }
  const results = await searchOpenverseMusic(createOpenverseClient(), {
    query: values.query,
    minSeconds: numberFlag('min-seconds', values['min-seconds']),
    maxSeconds: numberFlag('max-seconds', values['max-seconds']),
    limit,
  });
  process.stdout.write(`${JSON.stringify(results)}\n`);
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${message}\n`);
  process.exitCode = 1;
});
