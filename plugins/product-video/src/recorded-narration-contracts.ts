import { z } from 'zod';

import { kebabIdSchema } from './narrated-contracts';
import { hasForbiddenCaptionControl } from './narrated-resolved-contracts';
import { formatZodIssues, type RecordedPlan } from './recorded-contracts';

export const maxNarrationParts = 60;
export const maxNarrationPartCharacters = 2_000;
export const narrationTrackId = 'narration';

function plainText(maxLength: number) {
  return z
    .string()
    .trim()
    .min(1)
    .max(maxLength)
    .refine(
      (value) => !hasForbiddenCaptionControl(value) && !/<[^>]*>/u.test(value),
      'Use plain text only: no control characters or markup tags',
    );
}

const narrationPartSchema = z
  .object({
    scene: kebabIdSchema,
    text: plainText(maxNarrationPartCharacters),
    captions: z.array(plainText(200)).max(20).optional(),
    padMs: z.number().int().min(0).max(10_000).optional(),
  })
  .strict();

export const recordedNarrationSchema = z
  .object({
    schemaVersion: z.literal(1),
    kind: z.literal('recorded-narration'),
    parts: z.array(narrationPartSchema).min(1).max(maxNarrationParts),
  })
  .strict()
  .superRefine((script, context) => {
    const seen = new Set<string>();
    script.parts.forEach((part, index) => {
      if (seen.has(part.scene)) {
        context.addIssue({
          code: 'custom',
          message: `Scene "${part.scene}" is narrated more than once`,
          path: ['parts', index, 'scene'],
        });
      }
      seen.add(part.scene);
    });
  });

export type RecordedNarration = z.output<typeof recordedNarrationSchema>;
export type NarrationPart = RecordedNarration['parts'][number];

export function parseRecordedNarration(value: unknown): RecordedNarration {
  const result = recordedNarrationSchema.safeParse(value);
  if (!result.success) {
    throw new Error(
      `Invalid narration script:\n${formatZodIssues(result.error, 'narration')}`,
    );
  }
  return result.data;
}

/** Cross-checks between a narration script and the plan it voices. */
export function assertNarrationMatchesPlan(
  narration: RecordedNarration,
  plan: RecordedPlan,
) {
  if (plan.audio.some((track) => track.id === narrationTrackId)) {
    throw new Error(
      `The plan already has an audio track with id "${narrationTrackId}"; remove it or voice the unvoiced plan`,
    );
  }
  const order = new Map(plan.scenes.map((scene, index) => [scene.id, index]));
  let previousOrder = -1;
  for (const part of narration.parts) {
    const index = order.get(part.scene);
    if (index === undefined) {
      throw new Error(
        `Narration part for scene "${part.scene}": the plan has no such scene`,
      );
    }
    if (index <= previousOrder) {
      throw new Error(
        `Narration part for scene "${part.scene}" is out of order: parts must follow the plan's scene order`,
      );
    }
    previousOrder = index;
    const scene = plan.scenes[index]!;
    if (part.captions && part.captions.length > 0) {
      if (scene.kind === 'card') {
        throw new Error(
          `scene "${part.scene}": card scenes show their own text; captions go on clip scenes`,
        );
      }
      if (plan.captions.some((caption) => caption.scene === part.scene)) {
        throw new Error(
          `scene "${part.scene}" already has captions in the plan; remove them or drop the narration captions`,
        );
      }
    }
  }
}
