import { access } from 'node:fs/promises';

/**
 * Every render is encoded BT.709, limited range, and tagged so. Remotion 4's
 * default encodes with the BT.601 matrix and writes no tags, so a player that
 * assumes BT.709 for HD shows a saturated brand colour 18-19 levels off (#e0457b
 * decoded as 236,87,121). The verifiers require these tags (`validateProbe`).
 */
export const renderColorSpace = 'bt709' as const;

/**
 * End a render command that failed. When Chrome does not connect within
 * Remotion's 25 s (a loaded host), Remotion 4.0.545 rethrows without killing
 * it and keeps its pipes open, so `process.exitCode = 1` alone leaves the
 * command waiting forever. Exiting also ends that Chrome: Remotion starts it
 * under `setpriv --pdeathsig SIGKILL` when setpriv is installed.
 */
export function exitRenderWithError(error: unknown): never {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${message}\n`);
  process.exit(1);
}

/** Browsers tried when none is named: the Linux packages, then the macOS app bundles. */
export const defaultBrowserPaths = [
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
  '/snap/bin/chromium',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/Applications/Chromium.app/Contents/MacOS/Chromium',
] as const;

/** The browser paths a render tries, in order: `--browser-executable`, `REMOTION_BROWSER_EXECUTABLE`, then the defaults. */
export function browserCandidates(
  explicit: string | undefined,
  fromEnvironment: string | undefined = process.env.REMOTION_BROWSER_EXECUTABLE,
) {
  return [explicit, fromEnvironment, ...defaultBrowserPaths].filter(
    (candidate): candidate is string => Boolean(candidate),
  );
}

export async function firstAvailableBrowser(explicit: string | undefined) {
  const candidates = browserCandidates(explicit);

  for (const candidate of candidates) {
    try {
      await access(candidate);
      return candidate;
    } catch {
      continue;
    }
  }

  throw new Error(
    `No Chrome-compatible browser found (tried ${candidates.join(', ')}); pass --browser-executable or set REMOTION_BROWSER_EXECUTABLE`,
  );
}
