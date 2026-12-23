# `/learn-more-words`

Everyday phrasing steers AI toward its bland average ("make jumping feel better", "make the page look cleaner", "the alerts are noisy"). Naming the exact practitioner term (*coyote time*, *optical alignment*, *hysteresis*) directs the model into specialist territory in two words instead of two hundred.

`/learn-more-words` scans your own local Claude Code, Codex, and Antigravity session history (or any domain you name) and builds **2 to 3 short stepping-stone ladders** from where you are today up to rare concepts 5 levels ahead. Each word comes with a plain 1-line literal definition, an everyday analogy, and a short prompt you can steal right away.

![One ladder from a /learn-more-words run on the author's own session history: "why in the fuck do we need 400 subagents for anything?" leads to task granularity, bounded concurrency and spawn budget](../../../../docs/images/learn-more-words-subagents.png)

## Install

### Claude Code plugin (recommended)

```text
/plugin marketplace add StartupBros-com/hov-stack
/plugin install hov-stack@hov
```

Then run `/hov-stack:learn-more-words` in any session (or pass a craft: `/hov-stack:learn-more-words game feel`).

### Standalone single skill (Claude Code, Codex, Antigravity)

One line with the [`skills`](https://www.npmjs.com/package/skills) CLI:

```text
npx skills add StartupBros-com/hov-stack --skill learn-more-words -a claude-code -y
```

Then run `/learn-more-words`. `-a` names the agent to install for; leave it off and the CLI uses the agent you last picked, or the one it detects.

Or open your coding agent and paste:

> Install the `learn-more-words` skill from https://github.com/StartupBros-com/hov-stack/tree/main/plugins/hov-stack/skills/learn-more-words into my skills directory.

Requires no third-party packages. The bundled history miner (`scripts/mine-history.py`) uses Python 3.9+ standard library only.

## Usage

| Command | What it does |
| --- | --- |
| `/learn-more-words` | Mines your recent Claude Code, Codex, and Antigravity sessions, calibrates to what you already know, and prints 2 to 3 stepping-stone ladders from your own phrasing gaps. |
| `/learn-more-words game feel` | Builds stepping-stone ladders for a specific craft (typography, audio mixing, pricing, distributed systems, copywriting, etc.). |
| `/learn-more-words "combat feels floaty"` | Decodes a vague complaint into exact craft terms and shows a Before/After prompt rewrite. |
| `/learn-more-words --project my-app` | Focuses history mining on one project. |
| `/learn-more-words --all` | Expands history mining beyond the default 90-day window. |
| `/learn-more-words --current` | Analyzes only the current conversation without reading disk transcripts. |

## Example output

Given a complaint, `/learn-more-words "idk what any of this means it feels like process porn and ceremony"`:

![Ladder 2 of that run: "it feels like process porn and ceremony" leads to toil, goal displacement and ablation, ending with a Before/After rewrite of the complaint](../../../../docs/images/learn-more-words-process-porn.png)

A game-feel ladder in text:

```text
Ladder 1 · Making movement & jumping feel snappy
Everyday: "jumping feels unfair at ledges and sluggish in mid-air"
  → 🎯 Coyote time → 🪜 Apex hang-time → 🚀 Second-order spring dynamics
```

> 🎯 **Coyote time** (today's word): *allowing a jump for a tiny grace window (~100ms) right after walking off a ledge.*
> Named after Wile E. Coyote running off a cliff before falling, it turns maddening "I pressed jump!" misses into fair, crisp takeoffs.
> 💬 *"Add 100ms of coyote time and 120ms of jump buffering to the player controller."*

> 🪜 **Apex hang-time** (next level): *briefly lowering gravity right at the peak of a jump before snapping fall speed higher.*
> Like a basketball pausing for a split second at the top of its arc, it adds mid-air control without making the jump feel floaty (*Celeste*).
> 💬 *"Cut gravity near the jump apex for apex hang-time, then ramp fall gravity back up."*

> 🚀 **Second-order spring dynamics** (5 levels ahead): *driving animation overshoot, squash, and landing bounce with real spring math instead of fixed tweens.*
> Like a car's suspension soaking up bumps at any speed, AI replaces stiff preset animations with living procedural motion that reacts to every landing and turn.
> 💬 *"Replace fixed landing and follow-through tweens with a second-order spring-damper solver."*

## Follow-ups inside the same chat

After the ladders print, reply with:

- **`<word>`** to open a single-concept visual HTML explainer page with custom diagrams, failure poles, and close cousins.
- **`use <word>`** to get a short, open-ended copy-paste prompt grounded in your actual project so a fresh agent can find the highest-leverage place to apply it.
- **`more`** to pull 2 to 3 fresh ladders from other projects in your history.

## Privacy and context cost

This skill is invoke-only (`disable-model-invocation: true` in Claude Code, `allow_implicit_invocation: false` in Codex), so it adds zero ambient token load until you call it. The bundled `scripts/mine-history.py` runs locally on disk, skips automated worker/probe runs and `/tmp` folders, and redacts common secret patterns (API keys, GitHub/Slack/AWS tokens, JWTs, private keys, basic-auth URLs) before any text enters context.

Part of [hov-stack](https://github.com/StartupBros-com/hov-stack) by [House of Vibe](https://houseofvibe.ai) · MIT License.
