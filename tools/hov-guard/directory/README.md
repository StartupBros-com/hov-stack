# hov-guard

Stops an agent from destroying what you cannot get back, and stays out of the way of everything else.

An agent runs `make clean`. Three scripts down, a variable is empty:

```text
rm: hov-guard refused this rm. Nothing was removed.
rm: /home/user is the home folder, or a folder that holds it.
rm: If a variable was empty or a path came out wrong, print the path and name the folder you meant.
```

A check that reads only the command an agent types sees `make clean`. This one also stands in for `rm`, `git`, `terraform`, `kubectl`, `aws` and most of the big cloud tools, so in Bash it sees what a script really calls, with the paths filled in.

It needs Claude Code 2.1.295 or later and runs on Linux, macOS and Windows. Windows also needs [Git for Windows](https://git-scm.com/downloads/win). Open a new session after you install it.

## What it refuses

- Your home folder, a system folder, a disk
- A Git checkout or its history, a worktree with uncommitted work, a folder of projects
- A server, a cluster, a hosted project, a bucket with files in it, and the lock that keeps one of them from being deleted
- A database, a table, a volume, a backup
- A `git push` that would make your pipeline destroy a server or a database in your Terraform files, or that drops commits you do not have

Build folders, installed packages, temporary folders, single files, dry runs and test databases on this machine go straight through.

Most refusals name what to put in front of the command to let that one thing through. The worst ones have no such way: the agent is told to ask you, and you can run the command in a terminal of your own.

## What it saves

Before each command that can write, hov-guard copies the small files in the project that Git does not hold, such as `.env`, a local database or an edit you have not committed. When a command deletes or overwrites one, the agent is told, with the line that brings it back. `git reset --hard`, `git clean` and the like are not refused: the files they take are kept first. In temporary folders and caches nothing is kept.

## What it runs, writes and sends

- **It runs one program**, before and after each command and when a session starts. The program is written in Go. Its source is in [tools/hov-guard/redirects](https://github.com/StartupBros-com/hov-stack/tree/main/tools/hov-guard/redirects).
- **The plugin carries that program**, packed, once for each system, in `programs`. The first session unpacks the one for your system into the plugin's data folder. `programs/SHA256SUMS` names the commit and the hash of each, and [build.sh](https://github.com/StartupBros-com/hov-stack/blob/main/plugins/hov-guard/release/build.sh) makes the same bytes from that commit.
- **It reports to nobody and downloads no program.** There is no account and no telemetry. It uses the network for one thing only: before a `git push` that would delete or write over a branch or a tag, it asks that Git remote what is there, and fetches what would be deleted so that it can be put back.
- **It puts a folder of its own first on the `PATH`** of the session's shells. That is how `rm` or `terraform` in a script reaches the check.
- **It never approves or changes a command.** It refuses one or says nothing. Your permission rules and Claude Code's questions work as before.
- **It writes** copies of the files above to `/var/tmp/hov-guard-<your user id>` (on Windows `C:\ProgramData\hov-guard-<id>`) and to `.git/hov-guard` in a repository, readable by you alone (on Windows by its administrators too) and for two weeks, and a list of what it refused to `~/.local/state/hov-guard`. A copy of `.env` is a copy of your secrets. `HOV_GUARD_KEEP=off` in the environment Claude Code starts in turns the copies off.

## What it does not do

It prevents accidents. It is not a sandbox, and a command built to get around it will. Inside a script it sees only programs found through `PATH`: a script that calls `/bin/rm`, or Python code that deletes files itself, is not seen. It does not guard files that Claude writes with its own file tools.

In PowerShell on Windows it reads only the text that is typed, and it does not check what a `git` command would take, a push included. It refuses `Remove-Item -Recurse` on a folder that is not written out there. It does not see what a script deletes, nor a delete that the text hides: in a string that is run as a command, in `Invoke-Command` or `bash -c`, behind an alias or `& $name`, or after a `cd` into a folder that is only in a variable.

[The full list of what it checks and misses](https://github.com/StartupBros-com/hov-stack/blob/main/plugins/hov-guard/README.md), and [how it compares with other guards](https://github.com/StartupBros-com/hov-stack/blob/main/tools/hov-guard/compare/README.md).

## Turn it off or remove it

`claude plugin disable hov-guard` turns it off. `/plugin` removes it. The copies it saved stay until their two weeks are over or you delete them.
