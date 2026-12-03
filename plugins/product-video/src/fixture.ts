import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { publicDirectory } from './files';

function syntheticScreen(accent: string) {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 660" width="960" height="660">
  <rect width="960" height="660" fill="#102438"/>
  <rect width="960" height="76" fill="#19334e"/>
  <rect x="36" y="26" width="138" height="24" rx="12" fill="${accent}"/>
  <rect x="24" y="104" width="184" height="532" rx="16" fill="#19334e"/>
  <rect x="236" y="104" width="700" height="134" rx="16" fill="#244760"/>
  <rect x="236" y="266" width="336" height="370" rx="16" fill="#19334e"/>
  <rect x="600" y="266" width="336" height="370" rx="16" fill="#19334e"/>
  <path d="M280 560l76-65 47 40 103-133m132 96h246m-246 50h208" fill="none" stroke="${accent}" stroke-width="18" stroke-linecap="round"/>
</svg>\n`;
}

const fixtureAssets = [
  ['dashboard.svg', syntheticScreen('#2dd4bf')],
  ['dashboard-header.svg', syntheticScreen('#7dd3fc')],
  ['billing.svg', syntheticScreen('#a5b4fc')],
  [
    'fixture-logo.svg',
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 92 28" width="92" height="28">
  <rect width="92" height="28" rx="8" fill="#19334e"/>
  <path d="M18 14h20m8 0h28" stroke="#2dd4bf" stroke-width="7" stroke-linecap="round"/>
</svg>\n`,
  ],
] as const;

export async function prepareFixtureAssets(publicRoot = publicDirectory) {
  const targetDirectory = path.join(publicRoot, 'generated', 'prbot');
  await mkdir(targetDirectory, { recursive: true });

  return Promise.all(
    fixtureAssets.map(async ([name, svg]) => {
      const destination = path.join(targetDirectory, name);
      await writeFile(destination, svg);
      return destination;
    }),
  );
}
