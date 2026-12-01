import assert from 'node:assert/strict';
import { test } from 'node:test';

import narrationFixture from '../fixtures/recorded-narration.example.json';
import planFixture from '../fixtures/recorded-plan.example.json';
import { parseRecordedPlan } from './recorded-contracts';
import {
  assertNarrationMatchesPlan,
  parseRecordedNarration,
} from './recorded-narration-contracts';
import { checkVoicedSourceWindows, planVoicing } from './recorded-voice';
import { buildFakeAlignment } from './recorded-voice-fixture';

/** Slower than the 13-16 characters a second measured on real reads, so scenes grow more. */
const slowCharactersPerSecond = 12;
const gapS = 0.6;

test('the example plan and script parse and belong together', () => {
  const plan = parseRecordedPlan(planFixture);
  const narration = parseRecordedNarration(narrationFixture);
  assert.doesNotThrow(() => assertNarrationMatchesPlan(narration, plan));
});

test('the example leaves enough source after each clip for a slow read', () => {
  const plan = parseRecordedPlan(planFixture);
  const narration = parseRecordedNarration(narrationFixture);
  let startS = 0.3;
  const parts = narration.parts.map((part) => {
    const endS = startS + part.text.length / slowCharactersPerSecond;
    const span = { text: part.text, startS, endS };
    startS = endS + gapS;
    return span;
  });
  const voicings = planVoicing({
    plan,
    narration,
    alignment: buildFakeAlignment(parts),
    readSeconds: parts.at(-1)!.endS + 0.3,
    defaultPadMs: 900,
    minCaptionMs: 1_200,
  });
  assert.ok(
    voicings.some((voicing) => voicing.afterMs > voicing.beforeMs),
    'the slow read should lengthen at least one scene',
  );
  assert.deepEqual(
    checkVoicedSourceWindows({
      plan,
      voicings,
      sourceDurationsMs: { app: 20_000 },
      allowOverlap: false,
      readDirectory: '/work/voiced/read',
    }),
    [],
  );
});
