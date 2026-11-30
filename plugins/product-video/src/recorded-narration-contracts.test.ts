import assert from 'node:assert/strict';
import { test } from 'node:test';

import { buildSmokeVoicePlan } from './recorded-voice-fixture';
import {
  assertNarrationMatchesPlan,
  parseRecordedNarration,
} from './recorded-narration-contracts';

const plan = () => buildSmokeVoicePlan({ runId: 'unit-run' });

const script = (parts: unknown[]) => ({
  schemaVersion: 1,
  kind: 'recorded-narration',
  parts,
});

test('a script parses, with optional captions and pad', () => {
  const parsed = parseRecordedNarration(
    script([
      { scene: 'intro', text: '  Hello there.  ' },
      {
        scene: 'first-look',
        text: 'Open it. Read it.',
        captions: ['Open it.'],
        padMs: 0,
      },
    ]),
  );
  assert.equal(parsed.parts[0]?.text, 'Hello there.');
  assert.equal(parsed.parts[1]?.padMs, 0);
});

test('malformed scripts are refused', () => {
  const refused = (value: unknown, pattern: RegExp) =>
    assert.throws(() => parseRecordedNarration(value), pattern);
  refused(script([]), /narration\.parts/);
  refused(script([{ scene: 'intro', text: '' }]), /narration\.parts\.0\.text/);
  refused(
    script([{ scene: 'intro', text: 'x'.repeat(2_001) }]),
    /narration\.parts\.0\.text/,
  );
  refused(
    script([{ scene: 'intro', text: 'Say <b>this</b>' }]),
    /plain text only/,
  );
  refused(
    script([{ scene: 'intro', text: 'Hi', captions: ['x'.repeat(201)] }]),
    /narration\.parts\.0\.captions\.0/,
  );
  refused(
    script([{ scene: 'intro', text: 'Hi', padMs: 10_001 }]),
    /narration\.parts\.0\.padMs/,
  );
  refused(script([{ scene: 'intro', text: 'Hi', padMs: 1.5 }]), /padMs/);
  refused(
    script([
      { scene: 'intro', text: 'A' },
      { scene: 'intro', text: 'B' },
    ]),
    /narrated more than once/,
  );
  refused(
    script(Array.from({ length: 61 }, () => ({ scene: 'intro', text: 'A' }))),
    /narration\.parts/,
  );
  refused({ ...script([{ scene: 'intro', text: 'A' }]), extra: 1 }, /Invalid/);
});

test('parts must name plan scenes, in the plan order', () => {
  const ok = parseRecordedNarration(
    script([
      { scene: 'intro', text: 'A' },
      { scene: 'second-look', text: 'B' },
    ]),
  );
  assert.doesNotThrow(() => assertNarrationMatchesPlan(ok, plan()));
  assert.throws(
    () =>
      assertNarrationMatchesPlan(
        parseRecordedNarration(script([{ scene: 'nope', text: 'A' }])),
        plan(),
      ),
    /scene "nope": the plan has no such scene/,
  );
  assert.throws(
    () =>
      assertNarrationMatchesPlan(
        parseRecordedNarration(
          script([
            { scene: 'second-look', text: 'B' },
            { scene: 'intro', text: 'A' },
          ]),
        ),
        plan(),
      ),
    /"intro" is out of order/,
  );
});

test('captions on a card scene are refused', () => {
  assert.throws(
    () =>
      assertNarrationMatchesPlan(
        parseRecordedNarration(
          script([
            { scene: 'intro', text: 'Hi there.', captions: ['Hi there.'] },
          ]),
        ),
        plan(),
      ),
    /card scenes show their own text; captions go on clip scenes/,
  );
});

test('captions on a scene that already has plan captions are refused', () => {
  const withCaptions = {
    ...plan(),
    captions: [
      {
        id: 'own',
        scene: 'first-look',
        startMs: 2_000,
        endMs: 3_000,
        text: 'Own',
      },
    ],
  };
  assert.throws(
    () =>
      assertNarrationMatchesPlan(
        parseRecordedNarration(
          script([{ scene: 'first-look', text: 'Hi.', captions: ['Hi.'] }]),
        ),
        withCaptions,
      ),
    /scene "first-look" already has captions in the plan/,
  );
});

test('a plan that already has a narration track is refused', () => {
  const voiced = {
    ...plan(),
    audio: [
      ...plan().audio,
      { id: 'narration', path: 'n.wav', atMs: 0, volume: 1 },
    ],
  };
  assert.throws(
    () =>
      assertNarrationMatchesPlan(
        parseRecordedNarration(script([{ scene: 'intro', text: 'A' }])),
        voiced,
      ),
    /already has an audio track with id "narration"/,
  );
});
