# Notices

This repository is MIT-licensed under its root `LICENSE`, except the third-party
material listed here. Each item carries its own licence file.

- **Skills.** [`plugins/hov-stack/NOTICE.md`](plugins/hov-stack/NOTICE.md) lists every skill
  in the pack whose licence differs from the root one, with its source, licence and
  copyright holder.
- **`mods/agent-radar/`**, from https://github.com/hamzafer/claude-code-mods. MIT,
  Copyright (c) 2026 Hamza Zafar: [`mods/agent-radar/LICENSE`](mods/agent-radar/LICENSE).
  The pin and the local fixes are in [`mods/agent-radar/NOTICE.md`](mods/agent-radar/NOTICE.md).
- **`skills-patches/papers/`**, from the publisher Jeffrey's Skills. MIT as the publisher
  declares it, with no copyright holder named:
  [`skills-patches/papers/LICENSE`](skills-patches/papers/LICENSE). The source record is
  [`skills-patches/papers/UPSTREAM.md`](skills-patches/papers/UPSTREAM.md).
- **`skills-patches/de-slopify/scripts/`**, the fact-check scripts, from
  https://github.com/Aboudjem/humanizer-skill. MIT, Copyright (c) 2026 Adam Boudjemaa:
  [`skills-patches/de-slopify/scripts/facts.LICENSE`](skills-patches/de-slopify/scripts/facts.LICENSE).
  The pin is in [`skills-patches/de-slopify/scripts/UPSTREAM.md`](skills-patches/de-slopify/scripts/UPSTREAM.md).

- **Torn-line recovery** in `scripts/session-search.py` and `tools/hov-search/src/evidence.rs`,
  adapted from [franken_agent_detection 0.4.1](https://github.com/Dicklesworthstone/franken_agent_detection/blob/0aa31157d399370a2fa19faa0341dc1725324880/src/connectors/jsonl.rs).
  MIT, Copyright (c) 2026 Jeff Emanuel: [license](tools/hov-search/franken_agent_detection.LICENSE).

## What is not here

The author's other overlays, including the de-slopify `SKILL.md`, replace or patch
third-party skills, most of them from a paid library whose terms forbid redistribution,
and they carry no licence file. They are not part of this repository; they live in the
author's private overlay (issue #42).
