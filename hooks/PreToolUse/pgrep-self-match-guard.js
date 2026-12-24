#!/usr/bin/env node
'use strict';
/**
 * hov-stack:retired-hook-stub
 *
 * A no-op PreToolUse hook. The template registered this path from 2026-12-01
 * to 2026-12-10, and an install whose settings.json setup never
 * merged still runs it before every Bash call. A registered file that is gone
 * fails there with "Cannot find module".
 *
 * So the path stays for good: it reads and discards the payload, writes
 * nothing and exits 0. It must read before exiting, or a payload past the
 * 64 KiB pipe buffer leaves Claude Code's write with EPIPE.
 * tests/hook-registrations.test.py fails if any file a template revision
 * registered is deleted.
 */
process.stdin.resume();
