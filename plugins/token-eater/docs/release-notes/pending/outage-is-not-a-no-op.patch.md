## Highlights

- When Claude is down or its key is wrong, a run now says so. Before, it finished as "no changes needed".
- A Claude run no longer stops as rate-limited because an id, a time or its own summary contains "429" or "rate limit". An empty credit balance now does stop it.
- If the service fails after it has committed work, the draft pull request now says the change may be incomplete.

## Details

Claude Code prints a normal-looking result when the service fails, with `is_error: true`, and the Claude runner reported it as a success with nothing changed. It now returns an error with Claude's own message, and looks for a rate limit only in the text of a failed run. The grok runner reads 429 only when it stands alone.
