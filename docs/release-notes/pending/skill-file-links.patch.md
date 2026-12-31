## Highlights

- When a skill's file is a link to some other file, such as a key, the note about a changed skill no longer pastes that file's text into the chat.

## Details

A cloned project could have used such a link to put a private file into the chat without a permission prompt. This affects a `./setup` checkout updated on 2026-12-31 (UTC) before this fix. The next update brings it, and no plugin was published with it. The hook now shows lines only from a `SKILL.md` among your own skills and plugins, or one that really lies in the project or in a folder above it; for any other it names the path, so your permission rules decide whether Claude may read it. A pipe, a device, a huge file or a page made to be slow to compare can no longer hold up a step.
