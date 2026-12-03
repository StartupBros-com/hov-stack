import assert from 'node:assert/strict';
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import { parseTourManifest } from './contracts';
import { fixtureManifestPath, readJsonFile } from './files';
import { prepareFixtureAssets } from './fixture';

test('prepares every legacy fixture asset locally from an empty public directory', async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), 'product-video-assets-'));
  try {
    const manifest = parseTourManifest(await readJsonFile(fixtureManifestPath));
    const expected = [
      manifest.brand.logo,
      ...manifest.scenes.map(({ image }) => image),
    ]
      .map((file) => path.join(root, file))
      .sort();

    const files = await prepareFixtureAssets(root);
    assert.deepEqual([...files].sort(), expected);
    assert.equal(new Set(files).size, files.length);
    const directory = path.join(root, 'generated', 'prbot');
    assert.deepEqual(
      (await readdir(directory)).sort(),
      files.map((file) => path.basename(file)).sort(),
    );

    const images: string[] = [];
    for (const file of files) {
      const svg = await readFile(file, 'utf8');
      images.push(svg);
      assert.equal(path.extname(file), '.svg');
      assert.match(svg, /^<svg xmlns="http:\/\/www\.w3\.org\/2000\/svg" /);
      assert.doesNotMatch(
        svg,
        /<!|<(?:image|script|foreignObject|text)\b|(?:href|src)=|url\(/i,
      );
    }
    assert.equal(new Set(images).size, images.length);

    const raster = path.join(directory, 'dashboard.webp');
    await writeFile(raster, 'separately supplied input');
    assert.deepEqual(await prepareFixtureAssets(root), files);
    assert.deepEqual(
      await Promise.all(files.map((file) => readFile(file, 'utf8'))),
      images,
    );
    assert.equal(await readFile(raster, 'utf8'), 'separately supplied input');
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
