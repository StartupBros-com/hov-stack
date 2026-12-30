## Highlights

- Setup now asks whether search of past sessions should also match by meaning, with a small model on your computer or with Google. Words only stays the default.
- With only a Google key, new sessions now get meaning search by themselves. Before, the scheduled update skipped them.
- A date with a time but no seconds, such as 2026-12-24T14:30, now limits a search to that minute. Before, the time was dropped without a word.

## Details

Save a Gemini API key in `~/.config/hov-search/gemini-key` and `session-search.timer` keeps `cards.vec` up to date with Google, at the pace hov-search picks for it. A `GEMINI_API_KEY` that is set for something else never does that. A Google key and session cards also no longer go to the address in `~/.config/hov-search/endpoint`, which belongs to a local server.

Work is no longer lost when a model stops answering halfway: what is done is kept and the next run goes on from there. A change of model builds its file beside the old one, which keeps serving searches until the new one has every session.

`--since` and `--until` take `YYYY-MM-DDTHH:MM`, with or without seconds, `Z` or an offset such as `-05:00`. A time that cannot be read is an error, in the MCP tools too, where it used to search every date.
