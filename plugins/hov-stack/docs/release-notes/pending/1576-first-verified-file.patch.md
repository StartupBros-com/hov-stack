## Highlights

- When two workers submit the same file at the same moment, both now use the first complete copy instead of the second replacing it.
- A worker can start its next edit after the recorder has captured a file without leaving the wrong contents under the previous try's ID.

## Details

`record.py try` and the round runner now identify and publish the same snapshot. They check the winning file before scoring and leave a conflicting file untouched. If a file changes while it is read, the recorder reads it again, and asks for a retry if it keeps changing. Volumes without hard links, such as exFAT, still work; there, two workers submitting at the same instant can still swap in an identical copy. A recorder that is killed mid-write can leave a `.part-` file beside the kept copies. Sync does not commit it, and it is safe to delete. Folder submissions and existing try IDs are unchanged. This does not repair previously damaged copies.
