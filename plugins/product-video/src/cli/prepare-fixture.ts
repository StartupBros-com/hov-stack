import { prepareFixtureAssets } from '../fixture';

const HELP = `Generate neutral local assets for the credential-free product-video fixture.

Usage:
  pnpm exec tsx src/cli/prepare-fixture.ts

Effects:
  Writes four synthetic SVGs into public/generated/prbot.
  Does not access the network, authenticate, or publish anything.
`;

async function main() {
  if (process.argv.includes('--help')) {
    process.stdout.write(HELP);
    return;
  }

  const files = await prepareFixtureAssets();
  process.stdout.write(`${JSON.stringify({ prepared: files }, null, 2)}\n`);
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${message}\n`);
  process.exitCode = 1;
});
