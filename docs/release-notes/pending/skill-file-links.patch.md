## Highlights

- When a skill's file is a link to some other file, such as a key, the note about a changed skill no longer pastes that file's text into the chat.

## Details

A cloned project could have used such a link to put a private file into the chat without a permission prompt. This affects 0.25.0, where the note came with a reload and after a compaction. The hook now shows lines only from a file that is itself named `SKILL.md`; for any other it names the path, so your permission rules decide whether Claude may read it. It also leaves pipes, devices and files over 1 MB alone, which could hold a step up until the hook timed out.
