## Highlights

- hov-guard no longer reports a loss in the temporary folder when another program removes its own file there.

## Details

A command that only wrote a text mentioning `/tmp` and `rm` had the small files directly in `/tmp` copied. If another program then removed one, such as a lock file, the agent was told that its command had deleted it. A temporary folder itself now counts as throwaway, like everything below it.

The README now says which cloud tools are checked inside a script, and links to our comparison with DCG, including what you would give up by switching.
