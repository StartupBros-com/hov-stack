## Highlights

- When two workers submit the same file, the second now reuses the first copy instead of replacing it while a scorer may be reading it.
- A worker can start its next edit after the recorder has captured a file without leaving the wrong contents under the previous try's ID.

## Details

`record.py try` and the round runner now identify and publish the same snapshot. They check the winning file before scoring and leave a conflicting file untouched. If a file changes while it is read, the recorder reads it again, and asks for a retry if it keeps changing. Volumes without hard links, such as exFAT, still work. Folder submissions and existing try IDs are unchanged. This does not repair previously damaged copies.
