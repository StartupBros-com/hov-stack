## Highlights

- Searching past sessions by date goes by when each message was written, so a long session no longer brings back old messages.
- Each message that a session search finds now shows when it was written, whenever the session recorded a time.

## Upgrade

The first index run after you update builds the search index again from your saved sessions. Until that run starts, a search stops with a message about the index format. Until the index is complete, a search finds only what has been indexed again. `hov-search status` shows how many sessions are in it.
