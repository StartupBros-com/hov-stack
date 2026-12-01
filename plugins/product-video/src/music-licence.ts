// Bundle-safe: RecordedTour imports this through recorded-contracts, so it
// must not import Node built-ins. File helpers live in music-licence-files.ts.
import { z } from 'zod';

export const allowedMusicLicences = [
  'elevenlabs-paid-plan',
  'cc0',
  'pdm',
  'cc-by',
  'supplied',
] as const;
export const musicLicenceEditNote =
  'Edited for this video: trimmed, faded and level-adjusted.';
export const elevenLabsMusicTermsUrl = 'https://elevenlabs.io/music-terms';

const httpsUrlSchema = z
  .string()
  .max(2_000)
  .refine((value) => {
    try {
      return new URL(value).protocol === 'https:';
    } catch {
      return false;
    }
  }, 'must be an https URL');

const isoDateTimeSchema = z
  .string()
  .max(64)
  .refine(
    (value) =>
      /^\d{4}-\d{2}-\d{2}T/.test(value) && !Number.isNaN(Date.parse(value)),
    'must be an ISO-8601 date-time',
  );

export const musicLicenceSchema = z
  .object({
    schemaVersion: z.literal(1),
    kind: z.literal('music-licence'),
    sha256: z.string().regex(/^[a-f0-9]{64}$/, 'must be a hex sha256'),
    source: z.enum(['elevenlabs', 'openverse', 'supplied']),
    licence: z.enum(allowedMusicLicences),
    licenceVersion: z.string().min(1).max(20).optional(),
    licenceUrl: httpsUrlSchema.optional(),
    title: z.string().min(1).max(200),
    creator: z.string().max(200).optional(),
    sourceUrl: httpsUrlSchema.optional(),
    attribution: z.string().max(1_000).optional(),
    obtainedAt: isoDateTimeSchema,
    elevenlabs: z
      .object({
        modelId: z.string().min(1).max(100),
        songId: z.string().max(200).nullable(),
        prompt: z.string().min(1).max(4_000),
        musicLengthMs: z.number().int().positive(),
        forceInstrumental: z.literal(true),
        planTier: z.string().min(1).max(100),
      })
      .strict()
      .optional(),
    openverse: z
      .object({
        id: z.string().min(1).max(200),
        provider: z.string().min(1).max(200),
        source: z.string().min(1).max(200),
        transcodedFrom: z.string().min(1).max(50).optional(),
      })
      .strict()
      .optional(),
    statement: z.string().min(1).max(1_000).optional(),
  })
  .strict();

export type MusicLicence = z.infer<typeof musicLicenceSchema>;

export function parseMusicLicence(
  value: unknown,
  label = 'Music licence',
): MusicLicence {
  const result = musicLicenceSchema.safeParse(value);
  if (!result.success) {
    const issue = result.error.issues[0];
    const field =
      issue && issue.path.length > 0 ? issue.path.join('.') : '(record)';
    throw new Error(
      `${label} is invalid at ${field}: ${issue?.message ?? 'unreadable'}`,
    );
  }
  return result.data;
}

export function getMusicLicenceProblems(record: MusicLicence): string[] {
  const problems: string[] = [];
  if (record.source === 'elevenlabs') {
    if (record.licence !== 'elevenlabs-paid-plan') {
      problems.push(
        'ElevenLabs music must carry the elevenlabs-paid-plan licence',
      );
    }
    if (!record.elevenlabs) {
      problems.push('ElevenLabs music needs the elevenlabs generation block');
    } else if (record.elevenlabs.planTier.trim().toLowerCase() === 'free') {
      problems.push('ElevenLabs music cannot be recorded against a free plan');
    }
    if (record.licenceUrl !== elevenLabsMusicTermsUrl) {
      problems.push(
        `ElevenLabs music licenceUrl must be ${elevenLabsMusicTermsUrl}`,
      );
    }
  } else if (record.source === 'openverse') {
    if (!['cc0', 'pdm', 'cc-by'].includes(record.licence)) {
      problems.push('Openverse music must be CC0, public domain or CC BY');
    }
    if (!record.openverse) {
      problems.push('Openverse music needs the openverse block');
    }
    if (!record.sourceUrl) {
      problems.push('Openverse music needs a sourceUrl');
    }
    if (!record.licenceUrl) {
      problems.push('Openverse music needs a licenceUrl');
    }
    if (record.licence === 'cc-by') {
      if (!record.creator?.trim()) {
        problems.push('CC BY music needs a creator');
      }
      if (!record.attribution?.trim().endsWith(musicLicenceEditNote)) {
        problems.push(
          `CC BY music attribution must end with "${musicLicenceEditNote}"`,
        );
      }
    }
  } else {
    if (record.licence !== 'supplied') {
      problems.push('Supplied music must carry the supplied licence');
    }
    if (!record.statement?.trim()) {
      problems.push(
        'Supplied music needs a statement saying where the file came from and why it may be used',
      );
    }
  }
  return problems;
}

export function musicLicenceLabel(record: MusicLicence): string {
  switch (record.licence) {
    case 'cc-by':
      return `CC BY${record.licenceVersion ? ` ${record.licenceVersion}` : ''}`;
    case 'cc0':
      return 'CC0';
    case 'pdm':
      return 'Public domain';
    case 'elevenlabs-paid-plan':
      return 'ElevenLabs (paid plan)';
    case 'supplied':
      return 'Supplied by the operator';
  }
}

export function musicCreditLine(record: MusicLicence): {
  line: string | null;
  required: boolean;
} {
  const attribution = record.attribution?.trim() || null;
  switch (record.licence) {
    case 'cc-by':
      return { line: attribution, required: true };
    case 'cc0':
    case 'pdm': {
      const line =
        attribution ??
        (record.creator
          ? `Music: "${record.title}" by ${record.creator}`
          : `Music: "${record.title}"`);
      return { line, required: false };
    }
    case 'elevenlabs-paid-plan':
      return { line: null, required: false };
    case 'supplied':
      // music:supplied records an attribution only when the licence asks for one.
      return { line: attribution, required: attribution !== null };
  }
}
