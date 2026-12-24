## Highlights

- Token Eater's spending limit now counts all of a session's use, so a run stops where you told it to.

## Details

- `eat.py spend` skipped requests whose stored session details had been cut short, which could make a busy session look free. It now reads the session id from those too.
