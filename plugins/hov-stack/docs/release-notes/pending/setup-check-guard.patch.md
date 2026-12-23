## Highlights

- The setup check now says when the git guard is not running or a default plugin is turned off, instead of reporting everything in place.

## Details

- The settings row is ok only when a `PreToolUse` hook for Bash in your `settings.json`, or the enabled `git-guard@hov` plugin, runs the guard. Otherwise it names how to turn it on; setup does not edit a file of yours to do it.
- When a hook of yours names the guard in a form setup cannot check, such as one behind `timeout`, the row says it could not tell.
- A default plugin you turned off shows as `disabled`, with the command that turns it back on. Setup never enables it.
- `--check` exits 1 in both cases, also when turning them off was your choice.
- The closing summary of `./setup` no longer says safety checks or dcg are active when no hook runs them.
