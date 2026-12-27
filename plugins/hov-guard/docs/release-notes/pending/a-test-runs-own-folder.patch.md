## Highlights

- An agent is no longer told that work is lost when a test run removes the temporary folder it made for itself.
- A delete that sends its errors to /dev/null no longer copies files from the system folders /dev, /proc and /sys.

## Details

The first is about folders such as `tmpj42x3rm1`, which Python's `tempfile` makes, and `.wrangler/tmp`. In our own use, 31 of 178 messages were about these, and none of the files was anyone's work. They are still saved for a while. The guard knows such a folder by its name and by its permissions: only its user can open it. One that somebody made, such as `tmp` or `tmp_run_001`, counts as before.
