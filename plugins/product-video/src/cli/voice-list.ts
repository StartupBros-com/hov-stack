import { parseArgs } from 'node:util';

import {
  createElevenLabsClient,
  defaultNarrationModel,
  loadApiKeyFromEnv,
} from '../elevenlabs';
import { buildVoiceList, formatVoiceList } from '../voice-list';

const HELP = `List the ElevenLabs voices, models and credits available to narrate with.

Usage:
  pnpm voice:list [--model ${defaultNarrationModel}] [--json]

Shows the subscription (tier, characters used of the limit, reset date), the
text-to-speech models (cost multiplier, maximum characters per request) and the voices:
your clones first (professional, then instant), newest first, then the rest by name, each
with its fine-tuning state for --model. Read-only: it never creates, changes or deletes
anything, and never prints the key. Requires ELEVENLABS_API_KEY.
`;

async function main() {
  const { values } = parseArgs({
    options: {
      help: { type: 'boolean', default: false, short: 'h' },
      json: { type: 'boolean', default: false },
      model: { type: 'string' },
    },
    strict: true,
  });
  if (values.help) {
    process.stdout.write(HELP);
    return;
  }
  const client = createElevenLabsClient({ apiKey: loadApiKeyFromEnv() });
  const list = buildVoiceList({
    subscription: await client.getSubscription(),
    models: await client.listModels(),
    voices: await client.listVoices(),
    modelId: values.model ?? defaultNarrationModel,
  });
  process.stdout.write(
    values.json ? `${JSON.stringify(list, null, 2)}\n` : formatVoiceList(list),
  );
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${message}\n`);
  process.exitCode = 1;
});
