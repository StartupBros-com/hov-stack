# hov-recall

When Claude Code compacts a long session, your agent keeps a summary and loses the exact details: the path, the commit, the link, what you said an hour ago. They are still in the session's own transcript on your disk. This plugin tells the agent to look there, and gives it a quick way to do it.

```text
you      What was the rollback id of that deploy?

agent    $ recall -s rollback
         [2026-12-30T23:53 result, line 25] ... preview: https://preview-edb84267b2.example.dev
         rollback id: rb_908a74ec8b26 log saved to /var/tmp/deploy-5f50f1da/full.log

         rb_908a74ec8b26
```

That is a real run, after a compaction that was told to keep only "a deploy ran fine".

## Install

In Claude Code:

```text
/plugin marketplace add StartupBros-com/hov-stack
/plugin install hov-recall@hov
```

Open a new session. It needs Python 3.8 or later, which macOS's developer tools and most Linux systems already have. On Windows it needs Git Bash.

The first time your agent runs it, Claude Code asks, as it does for any new command. Choose "Yes, and don't ask again for: recall *" and that covers every lookup in the project. (If another program called `recall` is on your PATH, the agent runs this one by its full path instead, and Claude Code asks again after an update.) To allow it everywhere, add this to `~/.claude/settings.json`:

```json
{ "permissions": { "allow": ["Bash(recall:*)"] } }
```

If you installed the whole harness with `./setup`, you already have this. Leave the plugin out.

## What it does

- **A note after each compaction**, about 100 tokens: before you rely on an exact detail that is not in front of you, run `recall -s WORDS`. A hook prints it. Nothing runs at any other time.
- **The `recall` command**, which searches this session's transcript and prints a few short, dated passages, best match first. `-s` searches everything, and `-u` only what you typed.

You can run it yourself too: type `! recall -s WORDS` in Claude Code.

It searches the session you are in. If you forked that session after a compaction, it also searches the original, up to the moment you forked. It reads another session only when it is given the file: `recall --transcript FILE WORDS`.

## Does it help?

We took 49 exact paths, commits and links that real compactions had dropped from our own sessions, and asked Claude Opus 5.6 for each one, in a clean Claude Code with none of our own settings.

| Right answers | without | with recall |
| --- | --- | --- |
| Asked directly | 34 of 49 | 49 of 49 |
| Asked as part of ordinary work, such as a line for a handoff note | 36 of 49 | 48 of 49 |

What to know about those numbers:

- Every question was about something the summary had dropped. Most of what you ask after a compaction is not, and there it makes no difference.
- They are our sessions, one model, with permission prompts off and no GitHub login. An agent that can look things up elsewhere may do better without this than the left column says.
- Two earlier runs of this test scored 46 and 44 each. They showed that recall lost track of forked sessions whose folder had moved; the table is the run after that fix, on the same questions.
- Looking something up adds a few seconds. The search itself took 0.7 s on a 111 MB transcript.

## What it does not do

- It matches words, not meaning. The agent picks the words, and tries others when the first ones find nothing.
- It hides passwords and keys it recognises by their shape or their name, and prints nothing if those rules fail to load. A secret in a form it does not know can still be shown to the agent, which has already seen it once.
- It cannot find what Claude Code has deleted. Transcripts are kept for 30 days unless you change `cleanupPeriodDays`.
- The command runs in Claude Code's Bash tool, not in its PowerShell tool. On Windows the note tells the agent so. It is not for claude.ai or Cowork, which do not take plugins that add a command.

## Others that do this

[alandotcom's `recall`](https://github.com/alandotcom/claude/tree/main/plugins/recall) also adds a note after a compaction and searches the current session, through an MCP tool that needs Node.js 22.19. [session-recall](https://github.com/buildingopen/session-recall) searches all your past sessions and reports on them. We have not compared them with this one.

## Remove it

```text
/plugin uninstall hov-recall@hov
```

It keeps no files, sends nothing anywhere, and logs nothing.
