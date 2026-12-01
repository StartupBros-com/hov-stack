import type {
  ElevenLabsModel,
  ElevenLabsSubscription,
  ElevenLabsVoice,
} from './elevenlabs';

/** Clones come first (professional, then instant), then everything else by name. */
function categoryRank(voice: ElevenLabsVoice) {
  if (voice.category === 'professional') return 0;
  if (voice.category === 'cloned') return 1;
  return 2;
}

function nameOf(voice: ElevenLabsVoice) {
  return voice.name ?? voice.voice_id;
}

export function sortVoices(voices: readonly ElevenLabsVoice[]) {
  return [...voices].sort((a, b) => {
    const rank = categoryRank(a) - categoryRank(b);
    if (rank !== 0) {
      return rank;
    }
    if (categoryRank(a) < 2) {
      const aCreated = a.created_at_unix ?? -Infinity;
      const bCreated = b.created_at_unix ?? -Infinity;
      if (aCreated !== bCreated) {
        return bCreated > aCreated ? 1 : -1;
      }
    }
    return nameOf(a).localeCompare(nameOf(b));
  });
}

export type VoiceRow = {
  id: string;
  name: string;
  category: string;
  created: string | null;
  gender: string | null;
  accent: string | null;
  fineTuning: string | null;
};

export function voiceRow(voice: ElevenLabsVoice, modelId: string): VoiceRow {
  return {
    id: voice.voice_id,
    name: nameOf(voice),
    category: voice.category ?? 'unknown',
    created:
      typeof voice.created_at_unix === 'number'
        ? new Date(voice.created_at_unix * 1_000).toISOString().slice(0, 10)
        : null,
    gender: voice.labels?.gender ?? null,
    accent: voice.labels?.accent ?? null,
    fineTuning: voice.fine_tuning?.state?.[modelId] ?? null,
  };
}

export type ModelRow = {
  id: string;
  name: string | null;
  costMultiplier: number | null;
  maxCharacters: number | null;
};

export function modelRows(models: readonly ElevenLabsModel[]): ModelRow[] {
  return models
    .filter((model) => model.can_do_text_to_speech)
    .map((model) => ({
      id: model.model_id,
      name: model.name ?? null,
      costMultiplier: model.model_rates?.character_cost_multiplier ?? null,
      maxCharacters:
        model.maximum_text_length_per_request ??
        model.max_characters_request_subscribed_user ??
        null,
    }));
}

export function buildVoiceList({
  subscription,
  models,
  voices,
  modelId,
}: {
  subscription: ElevenLabsSubscription;
  models: readonly ElevenLabsModel[];
  voices: readonly ElevenLabsVoice[];
  modelId: string;
}) {
  return {
    subscription: {
      tier: subscription.tier ?? null,
      charactersUsed: subscription.character_count,
      characterLimit: subscription.character_limit,
      resetsAt:
        typeof subscription.next_character_count_reset_unix === 'number'
          ? new Date(
              subscription.next_character_count_reset_unix * 1_000,
            ).toISOString()
          : null,
    },
    models: modelRows(models),
    model: modelId,
    voices: sortVoices(voices).map((voice) => voiceRow(voice, modelId)),
  };
}

export type VoiceList = ReturnType<typeof buildVoiceList>;

function table(headers: readonly string[], rows: readonly string[][]) {
  const widths = headers.map((header, column) =>
    Math.max(header.length, ...rows.map((row) => row[column]!.length)),
  );
  const line = (cells: readonly string[]) =>
    cells
      .map((cell, column) => cell.padEnd(widths[column]!))
      .join('  ')
      .trimEnd();
  return [line(headers), ...rows.map(line)].join('\n');
}

export function formatVoiceList(list: VoiceList) {
  const { subscription } = list;
  const dash = (value: string | number | null) =>
    value === null ? '-' : String(value);
  return [
    `Subscription: ${subscription.tier ?? 'unknown tier'}, ${subscription.charactersUsed} of ${subscription.characterLimit} characters used, resets ${subscription.resetsAt ?? 'unknown'}`,
    '',
    'Text-to-speech models',
    table(
      ['model', 'cost x', 'max characters'],
      list.models.map((model) => [
        model.id,
        dash(model.costMultiplier),
        dash(model.maxCharacters),
      ]),
    ),
    '',
    `Voices (clones first, newest first; fine-tuning shown for ${list.model})`,
    table(
      ['id', 'name', 'category', 'created', 'gender', 'accent', 'fine-tuning'],
      list.voices.map((voice) => [
        voice.id,
        voice.name,
        voice.category,
        dash(voice.created),
        dash(voice.gender),
        dash(voice.accent),
        dash(voice.fineTuning),
      ]),
    ),
    '',
  ].join('\n');
}
