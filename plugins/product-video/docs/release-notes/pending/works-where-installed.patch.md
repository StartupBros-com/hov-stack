## Highlights

- Product Video can be run from any folder with only the installed plugin, following the skill's own steps.
- A video that passes verification is copied into the folder you called from, so a plugin update no longer takes it with it.

## Upgrade

Nothing to do. The first run after an update installs the plugin's own locked packages.

## Details

- The skill says how to find the plugin folder, install its frozen lockfile once per version and run commands with `pnpm --dir`.
- `recorded:verify` and `narrated:verify` copy a passing MP4 to the calling folder as `<run-id>.mp4` and never overwrite a file there.
- Custom launch-film code goes in the user's folder and reaches the pinned Playwright and Remotion through a link to the plugin's packages.
- Removed paths and a script name that did not exist from the docs and the command help.
