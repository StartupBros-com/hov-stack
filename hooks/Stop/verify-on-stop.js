#!/usr/bin/env node
'use strict';
/**
 * hov-stack:retired-hook-stub
 *
 * A no-op Stop hook. The template registered this path from 2026-10-26 to
 * 2026-12-22, and an install whose settings.json setup never merged still
 * runs it when each turn ends. A registered file that is gone fails there
 * with "Cannot find module".
 *
 * So the path stays for good: it reads and discards the payload, writes
 * nothing and exits 0. It must read before exiting, or a payload past the
 * 64 KiB pipe buffer leaves Claude Code's write with EPIPE.
 * tests/hook-registrations.test.py fails if any file a template revision
 * registered is deleted.
 */
process.stdin.resume();
