import { escapeMarkdownCell } from './media-evidence';
import {
  type MusicLicence,
  getMusicLicenceProblems,
  musicCreditLine,
  musicLicenceLabel,
  parseMusicLicence,
} from './music-licence';

/**
 * The slice of a resolved manifest this module reads. The embedded licence is
 * read defensively: an old or hand-edited manifest may lack it.
 */
type MusicManifest = {
  audio: readonly { id: string; role?: string | undefined }[];
};

export type MusicCredit = { line: string; required: boolean };

export type MusicLicenceCheck = {
  trackId: string;
  /** The report cell, e.g. `recorded: CC0 - "Title" by Name (openverse)`. */
  observed: string;
  /** Set when the record is missing or unusable. */
  failure: string | null;
  record: MusicLicence | null;
};

function checkTrack(track: {
  id: string;
  licence?: unknown;
}): MusicLicenceCheck {
  const fail = (problem: string): MusicLicenceCheck => ({
    trackId: track.id,
    observed: `FAILED: ${problem}`,
    failure: problem,
    record: null,
  });
  if (track.licence === undefined || track.licence === null) {
    return fail(
      `Music track ${track.id} has no licence record; run music:generate, music:fetch or music:supplied and name the .licence.json in the plan`,
    );
  }
  let record: MusicLicence;
  try {
    record = parseMusicLicence(
      track.licence,
      `Music track ${track.id} licence`,
    );
  } catch (error) {
    return fail(error instanceof Error ? error.message : String(error));
  }
  const problems = getMusicLicenceProblems(record);
  if (problems.length > 0) {
    return fail(
      `Music track ${track.id} licence is not usable: ${problems.join('; ')}`,
    );
  }
  const by = record.creator ? ` by ${record.creator}` : '';
  return {
    trackId: track.id,
    observed: `recorded: ${musicLicenceLabel(record)} - "${record.title}"${by} (${record.source})`,
    failure: null,
    record,
  };
}

/** One check per music track, reading `licence` off each audio track. */
export function checkMusicLicences(manifest: MusicManifest) {
  return manifest.audio
    .filter((track) => track.role === 'music')
    .map((track) => checkTrack(track as { id: string; licence?: unknown }));
}

/**
 * Report rows for the mechanical-evidence table (one per music track) and the
 * failures to push. "recorded" is deliberate: verify shows that a record of an
 * allowed kind exists, not that the licence is true.
 */
export function musicLicenceRows(manifest: MusicManifest) {
  const checks = checkMusicLicences(manifest);
  if (checks.length === 0) {
    return {
      failures: [] as string[],
      rows: ['| Music licence | not checked: no music track |'],
    };
  }
  return {
    failures: checks.flatMap((check) => (check.failure ? [check.failure] : [])),
    rows: checks.map(
      (check) => `| Music licence | ${escapeMarkdownCell(check.observed)} |`,
    ),
  };
}

/** Credit lines for the video description, deduplicated, in track order. */
export function collectMusicCredits(manifest: MusicManifest): MusicCredit[] {
  const credits: MusicCredit[] = [];
  for (const check of checkMusicLicences(manifest)) {
    if (!check.record) continue;
    const { line, required } = musicCreditLine(check.record);
    if (line && !credits.some((credit) => credit.line === line)) {
      credits.push({ line, required });
    }
  }
  return credits;
}

/** The VERIFY.md "Music credits" section. */
export function musicCreditsSection(manifest: MusicManifest): string {
  const credits = collectMusicCredits(manifest);
  const body =
    credits.length === 0
      ? 'None required.'
      : `Paste into the video description:\n\n${credits
          .map(
            (credit) =>
              `- ${credit.line}${credit.required ? '' : ' (optional courtesy credit)'}`,
          )
          .join('\n')}`;
  return `## Music credits

${body}

Keep the licence record next to the audio file: automated claims such as YouTube Content ID do not check licences, and the record is what answers a dispute.
`;
}
