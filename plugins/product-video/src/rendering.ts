import { access } from 'node:fs/promises';

/**
 * Every render is encoded BT.709, limited range, and tagged so. Remotion 4's
 * default encodes with the BT.601 matrix and writes no tags, so a player that
 * assumes BT.709 for HD shows a saturated brand colour 18-19 levels off (#e0457b
 * decoded as 236,87,121). The verifiers require these tags (`validateProbe`).
 */
export const renderColorSpace = 'bt709' as const;

export async function firstAvailableBrowser(explicit: string | undefined) {
  const candidates = [
    explicit,
    process.env.REMOTION_BROWSER_EXECUTABLE,
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/snap/bin/chromium',
  ].filter((candidate): candidate is string => Boolean(candidate));

  for (const candidate of candidates) {
    try {
      await access(candidate);
      return candidate;
    } catch {
      continue;
    }
  }

  throw new Error(
    'No Chrome-compatible browser found; pass --browser-executable explicitly',
  );
}
