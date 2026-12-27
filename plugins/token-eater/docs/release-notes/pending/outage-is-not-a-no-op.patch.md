## Highlights

- When Claude is down or its key is wrong, a run now says so. Before, it finished as "no changes needed".
- Codex runs are no longer reported as out of credits. Every one was, because Codex repeats our prompt, and the prompt mentions rate limits.
- A Claude run no longer stops as rate-limited because an id, a time or its own summary contains "429" or "rate limit". An empty credit balance now does stop it.
- If the service fails after it has committed work, the draft pull request now says the change may be incomplete.

## Details

Claude Code prints a normal-looking result when the service fails, with `is_error: true`, and the Claude runner reported it as a success with nothing changed. Both the Claude and the Codex runner now look for a rate limit only in the error text of a failed run, return an error with the service's own message, and know the messages for a used-up plan or an empty balance. The grok runner reads 429 only when it stands alone. A pull request whose text cannot be read is no longer overwritten with the warning; the run says that it could not add it.
