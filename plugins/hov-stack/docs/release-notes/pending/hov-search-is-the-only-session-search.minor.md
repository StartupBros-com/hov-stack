<!-- queued plugin release -->

## Highlights

- Searching past sessions now always uses `hov-search`. The slower Python search that stood in for it is gone, so this search needs Rust once, to build the program.

## Upgrade

If you search with `session-search.py search`, install Rust from https://rustup.rs, run `bash scripts/install-hov-search.sh` in your hov-stack folder, then `python3 -I scripts/session-search.py index` until its summary shows nothing left. You can then delete `~/.local/share/session-search-fmt3`. If you already use `hov-search`, there is nothing to do.
