#!/usr/bin/env node
'use strict';

// Canonical implementation lives under hooks/lib/heavy-job-headroom.js so
// `hov-hooks` compiles and tracks it inside the `hooks` target root while
// preserving this CLI and module entrypoint unchanged.
const headroom = require('../hooks/lib/heavy-job-headroom');

if (require.main === module) headroom.main();

module.exports = headroom;
