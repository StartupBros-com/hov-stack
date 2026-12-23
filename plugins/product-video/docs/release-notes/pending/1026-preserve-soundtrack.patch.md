## Highlights

- A forced soundtrack replacement that fails now keeps the previous track, its licence record and its saved request.

## Upgrade

Nothing to do.

## Details

- `music:fetch` and `music:generate` prepare all replacement files in the output folder before publishing them, and restore the originals when a handled error interrupts publication. This is not atomic against a killed process or a machine crash.
- `music:fetch` now holds the same `.music-generate.lock` as `music:generate`, so two runs into one `--out-dir` cannot overlap. If no run is going, delete the lock.
- `music:generate` refuses a symlink, hard link or folder at any of its output names before it calls ElevenLabs.
