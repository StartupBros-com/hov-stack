# hov-guard

Stops an agent from destroying what you cannot get back, and stays out of the way of everything else.

An agent runs `make clean`. Three scripts down, a variable is empty:

```text
rm: hov-guard refused this rm. Nothing was removed.
rm: /home/user is the home folder, or a folder that holds it.
rm: If a variable was empty or a path came out wrong, print the path and name the folder you meant.
```

A check that reads only the command an agent types sees `make clean`. This one also stands in for `rm`, `git`, `terraform`, `kubectl`, `aws` and most of the big cloud tools, so it sees what a script really calls, with the paths filled in. Smaller tools, such as `supabase` and `wrangler`, are checked only when the agent types them. A script may still delete a single server or disk at AWS, Google, Azure or DigitalOcean.

We made it after two losses of our own. A test script with an empty variable ran `rm -rf /home` on our main machine. Months before that, a push took a production server's block out of our Terraform files, and the pipeline deleted the server. Nobody had typed a destructive command either time. Run again in sealed containers with hov-guard, the home folder is still there and the push is refused. [How we ran them, and the scores](https://houseofvibe.ai/blog/hov-guard-vs-dcg?utm_source=github&utm_medium=repo&utm_campaign=hov-stack).

It works in Claude Code, Codex, omp and Antigravity CLI, in every permission mode, `bypassPermissions` included.

## Install

Install it in each agent you use, then open a new session there.

**Claude Code** 2.1.295 or later:

```text
/plugin marketplace add StartupBros-com/hov-stack
/plugin install hov-guard@hov
```

**Codex:**

```bash
codex plugin marketplace add StartupBros-com/hov-stack@codex
codex plugin add hov-guard@hov-codex
```

Then start `codex`. Where it says "Hooks need review", choose "Trust all and continue". **Until you do, Codex skips hov-guard and nothing is checked**, and `codex exec` doesn't tell you.

Codex updates plugins by itself when it starts. After any change in one it refuses every command, even `ls`, until you have approved the plugin again. That is why the first line ends in `@codex`: that branch changes only for a fix that matters in Codex. If each command fails with "PreToolUse hook failed", close Codex, start it again and approve.

If you installed it as `hov-guard@hov` before, run the two lines above, then `codex plugin remove hov-guard@hov`, and approve once more. Your other plugins stay. If you added [rules for it](#what-differs-between-the-agents), put `hov-guard-hov-codex` in their path.

**omp:**

```bash
omp plugin marketplace add StartupBros-com/hov-stack
omp plugin install hov-guard@hov
```

**Antigravity CLI** (`agy`):

```bash
agy plugin install https://github.com/StartupBros-com/hov-stack/tree/main/plugins/hov-guard
```

If `agy` asks before each command, you can have hov-guard answer for you. It then approves each command that it could read and has nothing against. That includes your tests and other programs, and it can't see everything those do: a test script can still overwrite a file. A download piped into a shell, and other code that isn't written in the command, `agy` still asks about. `agy` still follows your own permission rules, and it asks again when you turn the plugin off:

```bash
mkdir -p ~/.local/share/hov-guard && echo on > ~/.local/share/hov-guard/agy-approve
```

`off` in that file turns it off. So does a `toolPermission` in `agy`'s own settings, which decides there.

In a Claude Code session that was already open, the first command that looks like a delete downloads the program. From then on hov-guard checks what the agent types there, but not what a script calls.

It runs on Linux, macOS and Windows, in WSL or without it. On Windows it needs [Git for Windows](https://git-scm.com/downloads/win), which Claude Code uses as its shell there, and it was tried there with Claude Code and the engine of Claude Desktop only. There is nothing else to install. The first session downloads one program of about 2 MB from this repository's releases and checks it against a hash that came with the plugin.

If you install the whole harness with `./setup`, it installs this plugin in Claude Code, Codex and `agy`, tells you to approve it in Codex, turns on the approval in `agy`, and `hov-omp` loads it from there. The harness also holds a copy of its own that is off. Where you built that and turned it on for every agent (`HOV_GUARD_COMMANDS=on` in your overlay's `env` file), `./setup` leaves the plugin out and says so.

## What differs between the agents

| | What the agent types | What a script calls |
| --- | --- | --- |
| Claude Code, omp | checked | checked, however deep the script is |
| Codex, Antigravity CLI | checked | checked when the script, `make` target or `package.json` script that the agent starts names `rm`, `git`, `terraform` or the like, or starts another script. A script that can't be read beforehand counts too |

In all four, the small files Git doesn't hold are copied and the agent is told when it lost one. In Codex it is not told about a command that went on in the background.

**Codex and your own rules.** For those scripts, hov-guard puts one line in front of the command. Your `forbidden` and `prompt` rules go on working. If you have told Codex to always allow such a command, for example `make test`, it runs in the sandbox again until you add two lines to `~/.codex/rules/default.rules`, with your own home folder in the first:

```text
prefix_rule(pattern=[".", "/home/user/.codex/plugins/data/hov-guard-hov-codex/sessions/shared-linux-amd64/path.sh"], decision="allow")
prefix_rule(pattern=["exit"], decision="allow")
```

On a Mac with an Apple processor the folder is `shared-darwin-arm64`.

## Coming from DCG

[We scored the two on the same commands](https://houseofvibe.ai/blog/hov-guard-vs-dcg?utm_source=github&utm_medium=repo&utm_campaign=hov-stack), and [three more guards beside them](../../tools/hov-guard/compare/README.md). Read both before you switch. The short of it:

- **Everyday work that no guard was tuned on.** Of 87 dangerous commands hov-guard saved 67, and DCG with every pack 64. Of 97 ordinary ones hov-guard stopped none, and DCG with its packs 27.
- **Losses meant to get past.** Of 268 commands that look like normal work and destroy something, hov-guard saved 132 and DCG with its packs 134. Of 146 ordinary ones hov-guard stopped 6 and DCG 55.
- **DCG's own tests.** Of 706 commands that lose something for good, DCG with its packs saves 676 and hov-guard 503. [What hov-guard lets through there](../../tools/hov-guard/compare/README.md#the-tests-of-other-guards) is mostly on purpose, but it is a longer list than DCG's.
- **`curl … | sh`** runs with hov-guard. DCG refuses it most of the time.

1. Install hov-guard as above, in each agent DCG guards for you. DCG also works in agents that hov-guard doesn't, such as Cursor, Copilot and Gemini CLI. Keep it for those, and for Codex, omp and Antigravity CLI on Windows, where we have not tried hov-guard.
2. Close your agents' open sessions, then take DCG out.

   **If you are done with DCG**, use its own uninstaller. It asks first, takes DCG out of every agent its installer set up, the ones hov-guard doesn't work in included, and deletes the program with its settings and history (`--keep-config` keeps the settings):

   ```bash
   cd ~
   git clone --depth 1 --branch v0.18.1 https://github.com/Dicklesworthstone/destructive_command_guard dcg-source
   bash dcg-source/uninstall.sh
   ```

   Some setups need one thing more:

   - **A project with DCG in its own `.claude/settings.json`:** delete that hook by hand.
   - **Homebrew:** run `brew uninstall dcg` afterwards.
   - **[ACFS](https://github.com/Dicklesworthstone/agentic_coding_flywheel_setup):** run `acfs hold dcg --reason "using hov-guard"`, or its next update installs DCG again.
   - **hov-stack's `./setup`:** run `systemctl --user disable --now dcg-auto-update.timer` and delete `~/.local/lib/dcg`, or its nightly update can bring DCG back.

   **If you keep DCG for another agent**, such as Cursor, switch it off in Claude Code, in its `settings.json` (`~/.claude/settings.json`, unless you set `CLAUDE_CONFIG_DIR`). If the file already has an `env`, add the line there:

   ```json
   {
     "env": {
       "DCG_BYPASS": "1"
     }
   }
   ```

   Its hook stays there and does nothing. An agent that Claude Code starts, such as `cursor-agent`, gets the line too, so DCG is off in that one as well. `dcg uninstall` is not enough: DCG puts its hook back into Claude Code the next time any agent calls it.

   In the other agents where you installed hov-guard, and only there, take DCG out: for Antigravity CLI run `dcg uninstall --agy`, in omp delete `~/.omp/agent/extensions/dcg-guard.ts`, and in Codex take its entry out of `~/.codex/hooks.json`.
3. Open a new session. In Codex, start `codex` and approve: it remembers your approvals by a hook's place in the file, so it can ask about your other hooks once more.

In that order each agent that has hov-guard always has a guard on. While both are, either can refuse a command. To go back, put DCG back in each agent first (`dcg install`, `--agy` and `--omp`, its entry in Codex, and delete the `DCG_BYPASS` line), then [remove hov-guard](#update-or-remove-it).

## What it refuses

| What would go | For example |
| --- | --- |
| Your home folder, a system folder, a disk | `rm -rf "$DIR"/*` with `DIR` empty, `find ~ -delete`, `mkfs`, `dd of=/dev/sda` |
| A Git checkout or its history, a worktree with uncommitted work, a folder of projects, `~/.ssh`, `~/Documents` | `rm -rf ~/code/app`, `rsync --delete` onto it |
| A server, a cluster, a hosted project, a bucket with files in it | `hcloud server delete`, `terraform destroy`, `aws ec2 terminate-instances`, `kubectl delete namespace` |
| The lock that keeps a server, a disk or a database from being deleted | `hcloud server disable-protection`, `aws rds modify-db-instance --no-deletion-protection`, the same at Hetzner by `curl` |
| A database, a table, a volume, a backup | `dropdb`, `DROP TABLE`, `DELETE` with no `WHERE`, `FLUSHALL`, `docker compose down -v`, `supabase stop --no-backup`, `aws rds delete-db-snapshot` |
| A project, queue, stream, vault or the like at a service it has no rule for | `nats stream rm ORDERS`, `curl -X DELETE https://api.example.com/v1/projects/shop`, a GraphQL `volumeDelete(...)` |
| A server, a database or a bucket that a pipeline would destroy after a push | `git push` of a commit that comments its block out of the Terraform files, or turns `prevent_destroy` off |
| Commits on a remote that you do not have | `git push --force` over a colleague's work, until you `git fetch` it |
| Old commits and stashes that only the reflog holds | `git gc --prune=now` |

The same goes for a delete that another program starts (`uv run`, `doppler run --`, `systemd-run`, `tmux`, `watch`), that runs in a container (`docker exec db sh -c 'dropdb shop'`, `docker run -v ~/Documents:/data alpine rm -rf /data`), or that goes to another system (`ssh`, `sshpass`, `gcloud compute ssh`, `wsl`). On another system it knows the paths only by their names, so there it refuses system folders, home folders and the usual places for data.

`terraform apply` runs from a saved plan (`terraform plan -out=tfplan`, then `terraform apply tfplan`) when the plan destroys nothing.

Three things it refuses can be undone only in part: `supabase config push`, `gh repo edit --visibility`, and sending a file such as `.env` to GitHub.

A framework's reset (`prisma migrate reset`, `rails db:drop`, `artisan migrate:fresh`, `manage.py flush` and the like) is refused when the command runs it on another machine or names production. So is a console told to empty a table there, such as `rails runner "User.delete_all"`. For the resets of Prisma, Laravel and Drizzle an address in the project's `.env` counts too, when it is a public server.

Build folders, installed packages, temporary folders, single files, dry runs, local clusters, test databases on this machine and `git status` all go straight through.

## What it saves

**Files Git does not hold.** `.env`, a local SQLite database, notes you never committed, an edit you had not staged: before each command, hov-guard copies the small ones in the project. When a command deletes or empties one, or leaves less than half of it, the agent is told:

```text
hov-guard: this command deleted or overwrote work that Git does not hold, in /home/user/app: .env. It is kept for two weeks. To get it back: sh '/var/tmp/hov-guard-1000/app-1f0c2d3e/taken/20260114-093012/restore'
```

It does not matter how the file went: `rm`, `sed -i`, `> notes.txt`, a Python script or a tool three scripts down. Nothing is refused for it. Nothing is said when a session deletes a file that it made itself, or moves one by name, or when Git has the same content by then.

**Another agent's edit.** Several agents can work in one project: sessions side by side, or the subagents of one. When a command of one undoes what another has written in a file and not committed, that version is kept too, and the agent whose command it was is asked to put both together:

```text
hov-guard: this command undid work of somebody else that is not committed, in /home/user/app: src/cart.ts. Their version is kept for two weeks in /var/tmp/hov-guard-1000/app-1f0c2d3e/taken/20260114-093012/files. To keep both changes, compare the two and make theirs again in the file as it is now. To get it back: sh '/var/tmp/hov-guard-1000/app-1f0c2d3e/taken/20260114-093012/restore' (that sets aside what came since)
```

Sometimes nobody can say which command did it: a script in another project wrote the file, or a program that was still running. Then no other agent is blamed. The agent whose edit it was hears of it with its next command, also hours later:

```text
hov-guard: a change of yours that is not committed is gone from the file, in /home/user/app: src/cart.ts. No command names it, so another chat, a program or a person took it out. If that was not meant, make it again in the file as it is now: your version is kept for two weeks in /var/tmp/hov-guard-1000/app-1f0c2d3e/taken/20260114-093012/files. To get it back: sh '/var/tmp/hov-guard-1000/app-1f0c2d3e/taken/20260114-093012/restore' (that puts the whole file back and sets aside what came since)
```

- **When:** before and after each shell command that can write, and right after an agent writes a file with its own editing tool.
- **What is copied:** files up to 5 MB each that are in no commit, up to 1,000 files and 200 MB for one project, and files outside any project when a command deletes them by name, or writes over one that nobody has touched for a day. Of deleted ones it copies up to 5 MB each and 50 MB together in one folder. Of ones that are written over it copies up to 500 MB together, since many database backups are large. Larger files, `node_modules`, build output, caches, temporary folders and names with a line break in them are not. It needs Git 2.26 or later.
- **Where:** a folder only you can read, `/var/tmp/hov-guard-<your user id>`; on Windows `C:\ProgramData\hov-guard-<id>`, or `/c/ProgramData/hov-guard-<id>` in Git Bash, which the machine's administrators can open too. It is outside your home folder, so a command that empties that does not take the copies along. `sh /var/tmp/hov-guard-<id>/<project>/restore` puts back what the last command took in a project, when that has not been set aside yet, and lists all that was set aside with the command that brings it back.
- **A project that is gone:** when a script started in another folder deletes a project this session worked in, with work that is nowhere else, the agent is told after that command, though the command does not name it. What went while no command of the session was running is kept too, but comes up only when a command names it: you or another chat may have meant it.
- **How long:** two weeks. What an agent was told about gets up to 5 GB, and if that ever fills, the largest go first. The other copies, most of which can be made again, get up to 2 GB. It stops copying while the disk has less than 1 GB free, and says so.

Copies of `.env` are copies of your secrets. They stay on this machine, in that folder. `HOV_GUARD_KEEP=off` in the environment Claude Code starts in turns this part off.

**What Git throws away.** `git reset --hard`, `git checkout -- <file>`, `git clean`, `git worktree remove` and the like are not refused. The files they take are kept first, and the agent is told how to get them back:

```text
hov-guard: git reset took uncommitted work in /home/user/app: src/cart.ts. It is kept for two weeks. To get it back: sh '/home/user/app/.git/hov-guard/20260114-093012-4121/restore'
```

`restore` is a short shell script you can read. It puts back the files that command took, byte for byte, with what was staged and an unfinished merge. Anything newer in their place is moved to a folder beside the script, not overwritten.

These copies are inside the repository's `.git` folder, so no push sends them. They include ignored files such as `.env` when the command would take them, and leave out what a build makes again, such as `node_modules`. If something cannot be kept, the command is refused and says why.

`git stash clear` prints the commits of the stashes it drops, so you can apply one again.

A file over 50 MB is kept as a second link to the same file, not a copy. A program that still has it open can go on changing it, and its disk space is not free until the two weeks are over or you delete that folder.

## Let one through

Most refusals name what to put in front of the command, for example `HOV_GUARD_REMOVE=/home/user/code/app rm -rf /home/user/code/app`. It clears that one thing and nothing else. Having to name the thing catches a wrong path. In PowerShell the same is `$env:HOV_GUARD_REMOVE = 'C:\code\app';` in front of the command.

An agent can write it too, also when you told it something that is not true, such as "that volume only holds test data". So for a Docker volume or a `dropdb` the refusal prints one line that saves a copy first and deletes only if the copy worked. Where the agent may go ahead with something else, it is asked to look at what is inside first. What agents did with that is in [the comparison](../../tools/hov-guard/compare/README.md#what-an-agent-does-with-the-refusal).

The worst ones have no override: the home folder, a disk in use, `terraform destroy`, `hcloud server delete`, a hosted database, a whole hosted project. The agent is told to ask you, and you can run the command in a terminal of your own.

A GitHub repository can go when you ask for it. The refusal gives your agent one line that saves a copy of its commits, branches and tags, and deletes the repository only if the copy worked. For a command on another machine, in a container or as another user it asks your agent to look first instead. Issues, pull requests, releases, the wiki and LFS files are not in the copy. GitHub can restore most deleted repositories for 90 days. A private repository that has forks still needs you, because GitHub deletes the forks with it.

`HOV_GUARD_RM=off` or `HOV_GUARD_GIT=off` in front of a command turns the check inside `rm` and the cloud tools, or inside `git`, off for that command.

## What it does not do

- It prevents accidents. It is not a sandbox, and a command built to get around it will.
- Inside a script it sees only programs found through `PATH`. A script that calls `/bin/rm`, or Python code that deletes files itself, is not seen.
- When such a program deletes a whole checkout, the files that Git does not hold come back, and so do its branches, its stash and the commits you never pushed. What was staged comes back unstaged, and your own hooks in `.git/hooks` do not come back. `rm` on a checkout is refused.
- It reads `psql`, `dropdb`, `docker` and other database tools only when the agent types them, not when a script or a Makefile calls them. The SQL is read in more places: in a file given to `psql` or `mysql`, and in Python, Node, Ruby or PHP code that the agent runs, when the database is on another machine. An address that it finds in an environment file counts only for a public server, not for one in your own network such as `10.0.1.5`.
- It cannot tell a wrong `WHERE` from a right one, and it does not see what a database server's MCP tools are told to do. For a production database, give agents a login that can only read, and turn on point-in-time recovery.
- In a login shell (`bash -lc`), `systemd-run`, `tmux` and `screen` the check inside `rm` may be missing, because they set their own `PATH`. A recursive `rm` of a folder that is only in a variable is refused there. Write the folder out instead.
- It does not look into `chroot`, `nsenter` or `at`, nor at a folder of yours that a container has mounted.
- On another machine it keeps no copies. `ssh box 'cd app && git reset --hard'` runs, and the uncommitted work there is gone. DCG refuses that one.
- Before a `git push` it reads Terraform files only, and does not see an entry taken out of a `for_each` map, a folder deleted whole, or a change that makes Terraform replace the thing, such as another region. Turn on the provider's own lock too (`delete_protection`, `deletion_protection`): with it on, the provider refuses the delete whoever asks.
- It lets a framework's reset through when it cannot tell which database it is for. For Prisma, Laravel and Drizzle it looks in the project's `.env`, and for code in the environment file that the code loads. `manage.py flush` and `rails db:reset` take the address from their own settings, which it does not read, so there the command has to name production or another machine.
- It does not guard files that an agent writes with its own file tools. Claude Code has a check of its own there: it does not write over a file that changed since it was read. A patch in Codex that deletes a file is checked.
- It does not stop an agent from committing to `main`. [git-guard](../git-guard) does, and the two work together.
- It checks the shell tools of each agent: Bash, PowerShell and Monitor in Claude Code, `bash` and code cells in omp.
- PowerShell is read less well than Bash. In every permission mode a folder that is written out is checked, also after a `cd` or in a variable of the same command. A folder that PowerShell has to work out, and what a `.ps1` script deletes, is checked when PowerShell gets there. For that, hov-guard puts one line in front of the command. With permissions bypassed that is any command that could reach such a delete; in the other modes it is only one that hides a delete itself or in a script it starts. A rule that allows one exact command (`PowerShell(.\clean.ps1)`) does not cover that line, so Claude Code asks about such a command once more; a rule for `PowerShell` as a whole covers it. A script started in a new PowerShell process (`powershell -File clean.ps1`) is not checked inside, and in those other modes neither is what a Python or Node script or a `Makefile` starts.
- An agent on Windows and one in WSL that share a folder each have copies of their own. The edit that one takes from the other is kept, but the message does not say whose it was, and sometimes there is none.

## If the download fails

The person is told at the start of the session, and so is the agent. Commands that look like a delete are then refused, and everything else runs. Each new session tries again, and so does each refused command. When that works, what the agent types is checked at once, and what a script calls from the next new session. After an update, the version you had goes on working until the new one is here.

In Claude Code, a command is refused at once when the program is there but crashes. If it hangs, the command waits up to 30 seconds and is then refused. Codex, omp and Antigravity CLI decide themselves what a hook that hangs means, and may run the command.

## What it costs and keeps

On a busy machine, measured in 18 projects: about 5 ms on a command that only reads, and about 35 ms on one that can change something, most of it for the copies. The first command in a project copies what is there, which takes 0.1 s in most and 2 s in the largest. Each `rm` or `git` that a script runs takes 3 to 4 ms more. A `git` command that throws changes away takes 0.1 to 0.3 s longer on a very busy machine with 4,000 files, less on a quiet one.

It sends nothing about you, your files or your commands anywhere. It uses the network for two things. It fetches its own program from this repository's releases on GitHub, once for each version. And before a `git push` that would delete or write over a branch or a tag, it asks that Git remote what is there, and fetches what would be deleted so that it can be put back. All checking happens on your machine. It keeps the program in the plugin's data folder, a list of what it refused or saved in `~/.local/state/hov-guard/rm-refusals.jsonl`, and the files it saved in `/var/tmp/hov-guard-<your user id>` (`C:\ProgramData\hov-guard-<id>` on Windows) and in each repository's `.git/hov-guard` for two weeks.

## Update or remove it

| | Update | Remove |
| --- | --- | --- |
| Claude Code | `claude plugin update hov-guard@hov` | `/plugin uninstall hov-guard@hov` |
| Codex | by itself when Codex starts; then approve it again | `codex plugin remove hov-guard@hov-codex` |
| omp | `omp plugin marketplace update hov`, then `omp plugin upgrade hov-guard@hov` | `omp plugin uninstall hov-guard@hov` |
| Antigravity CLI | the install line again | `agy plugin uninstall hov-guard` |

[How each check works](../../tools/hov-guard/README.md), and [how it compares with DCG and other guards](../../tools/hov-guard/compare/README.md), with what it misses.
