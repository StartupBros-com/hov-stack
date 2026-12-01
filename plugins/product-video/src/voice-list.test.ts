import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ElevenLabsVoice } from './elevenlabs';
import { buildVoiceList, formatVoiceList, sortVoices } from './voice-list';

const voices: ElevenLabsVoice[] = [
  { voice_id: 'p-zed', name: 'Zed', category: 'premade' },
  {
    voice_id: 'c-old',
    name: 'Old clone',
    category: 'cloned',
    created_at_unix: 1_700_000_000,
  },
  {
    voice_id: 'pro-old',
    name: 'Old pro',
    category: 'professional',
    created_at_unix: 1_600_000_000,
    fine_tuning: { state: { eleven_v4: 'fine_tuned' } },
    labels: { gender: 'female', accent: 'neutral' },
  },
  { voice_id: 'p-amy', name: 'Amy', category: 'premade' },
  {
    voice_id: 'c-new',
    name: 'New clone',
    category: 'cloned',
    created_at_unix: 1_790_000_000,
  },
  {
    voice_id: 'pro-new',
    name: 'New pro',
    category: 'professional',
    created_at_unix: 1_780_000_000,
  },
  { voice_id: 'c-undated', name: 'Undated clone', category: 'cloned' },
];

test('clones come first, professional before instant, newest first, then the rest by name', () => {
  assert.deepEqual(
    sortVoices(voices).map((voice) => voice.voice_id),
    ['pro-new', 'pro-old', 'c-new', 'c-old', 'c-undated', 'p-amy', 'p-zed'],
  );
});

const list = buildVoiceList({
  subscription: {
    tier: 'creator',
    character_count: 1_234,
    character_limit: 100_000,
    next_character_count_reset_unix: 1_800_000_000,
  },
  models: [
    {
      model_id: 'eleven_v4',
      name: 'Model four',
      can_do_text_to_speech: true,
      maximum_text_length_per_request: 10_000,
      model_rates: { character_cost_multiplier: 1 },
    },
    {
      model_id: 'eleven_flash',
      can_do_text_to_speech: true,
      max_characters_request_subscribed_user: 40_000,
      model_rates: { character_cost_multiplier: 0.5 },
    },
    { model_id: 'not-speech', can_do_text_to_speech: false },
  ],
  voices,
  modelId: 'eleven_v4',
});

test('the list carries the subscription, speech models and per-model fine-tuning', () => {
  assert.deepEqual(list.subscription, {
    tier: 'creator',
    charactersUsed: 1_234,
    characterLimit: 100_000,
    resetsAt: '2027-01-15T08:00:00.000Z',
  });
  assert.deepEqual(
    list.models.map((model) => [
      model.id,
      model.costMultiplier,
      model.maxCharacters,
    ]),
    [
      ['eleven_v4', 1, 10_000],
      ['eleven_flash', 0.5, 40_000],
    ],
  );
  const proOld = list.voices.find((voice) => voice.id === 'pro-old');
  assert.deepEqual(proOld, {
    id: 'pro-old',
    name: 'Old pro',
    category: 'professional',
    created: '2020-09-13',
    gender: 'female',
    accent: 'neutral',
    fineTuning: 'fine_tuned',
  });
  assert.equal(
    list.voices.find((voice) => voice.id === 'c-new')?.fineTuning,
    null,
  );
});

test('the table shows every column in sorted order and never a key', () => {
  const text = formatVoiceList(list);
  const lines = text.split('\n');
  assert.match(
    lines[0]!,
    /^Subscription: creator, 1234 of 100000 characters used, resets 2027-01-15T08:00:00\.000Z$/,
  );
  assert.ok(
    lines.some((line) => /^model\s+cost x\s+max characters$/.test(line)),
  );
  assert.ok(lines.some((line) => /^eleven_flash\s+0\.5\s+40000$/.test(line)));
  assert.ok(!text.includes('not-speech'));
  const header = lines.findIndex((line) => line.startsWith('id '));
  assert.match(
    lines[header]!,
    /^id\s+name\s+category\s+created\s+gender\s+accent\s+fine-tuning$/,
  );
  const rows = lines
    .slice(header + 1, header + 8)
    .map((line) => line.split(/\s+/)[0]);
  assert.deepEqual(rows, [
    'pro-new',
    'pro-old',
    'c-new',
    'c-old',
    'c-undated',
    'p-amy',
    'p-zed',
  ]);
  assert.match(
    lines[header + 2]!,
    /pro-old\s+Old pro\s+professional\s+2020-09-13\s+female\s+neutral\s+fine_tuned$/,
  );
  assert.match(text, /fine-tuning shown for eleven_v4/);
});
