# hov-guard: offline decisions and experiments

Nothing here grants permission or changes DCG. The child-scope and [batch](#transactional-batch-trial-linux) trials run fixed workloads in disposable directories. Five parts can act on a live command, and only after they are installed and switched on: [the rm stand-in](#the-rm-stand-in-linux-off-by-default), which judges a removal while it runs, [the git stand-in](#the-git-stand-in-linux-off-by-default), which copies uncommitted work before a command discards it, [the cloud stand-in](#the-cloud-stand-in-linux-off-by-default), which reads a Terraform or Hetzner call a script makes, [the command check](#the-command-check-linux-off-by-default), which the `bash-all` hook asks before a command runs, and [the file copies](#the-file-copies-linux-macos-and-windows), which refuse nothing and keep what Git does not hold.

[compare/](compare/README.md) runs 848 invented commands against hov-guard, DCG and three more guards in a sandbox and reports what is left afterwards.

The [plugin](../../plugins/hov-guard/README.md) runs programs built from the commit that its `hooks/programs.sha256` names, so a change here does not reach it when it lands. To send it there, land the change first, without a release note. Then run `bash plugins/hov-guard/release/stage-assets.sh --pin origin/main` and commit the pins together with the note. The plugin's CI stops a release while the pins and the sources differ.

## The rm stand-in (Linux, off by default)

`redirects/rm`, built from `redirects/cmd/hov-rm`, is a program that takes `rm`'s place on `PATH`. The loss it stops does not appear in any command an agent types. This project's worst one was a test script that ran a recursive `rm` on `"$TMP/home"` after a failed `mktemp` had left `TMP` empty, two scripts below the command the agent ran (`tests/mktemp-checked-guard.test.sh` records it). A check that reads command text never sees that line. A program named `rm` is reached by every one of those scripts, and it judges the folder the path turned out to be, as it is on disk at that moment.

It refuses a recursive removal when the resolved path is:

| What the path turned out to be | Can be removed on purpose |
| --- | --- |
| The home folder or a folder that holds it; `/` or a folder directly under it; a folder directly under `/usr`, `/var`, `/home`, `/mnt`, `/Users`, `/Volumes`, `/private`, `/System` or `/Library`; a Windows drive's `Users` folder or a home folder in it, seen from WSL | no |
| Every entry in the home folder, as `*` there or `"$EMPTY"/*` names them | no |
| A Git checkout that is not inside another checkout, or a bare repository | yes |
| The history in a checkout's `.git` or in a bare repository: the folder itself, its objects, branches, tags and reflogs, the folder of worktree records, and the history of its submodules (`.git/modules` and each submodule's folder in it) | yes |
| A linked worktree that holds uncommitted work, or one Git cannot vouch for | yes |
| Every entry in a checkout, or in a linked worktree that holds uncommitted work | yes |
| A folder that holds checkouts, worktrees or bare repositories at any depth | yes |
| A folder with more than 250,000 folders in it, which is too many to search for checkouts | yes |
| A folder at the top of a Windows drive (`/mnt/c/Work`) or of a Windows home folder (`/mnt/c/Users/name/Documents`) | yes |
| A folder further down a Windows drive, and `~/backups` or a folder directly in it: a backup of the home folder does not reach the first, and mostly leaves out the second. Not one in, or named as, a temporary folder, a cache or a build folder (`tmp`, `Temp`, `cache`, `build`, `dist`, `out`, `output`, `target`, `node_modules`, `venv`, `scratch`) | yes |
| `.ssh`, `.gnupg`, `.age`, `.password-store`, `.aws`, `.azure`, `.kube`, `.docker`, `.config`, `.local`, `.claude`, `.codex`, `.mozilla`, `.thunderbird`, `Documents`, `Desktop`, `Pictures`, `Movies`, `Videos`, `Music` or `Library` at the top of the home folder | yes |
| A folder directly in `/var/lib`, `/usr/local/var` or `/opt/homebrew/var`, where each service keeps its data, and any folder below one of those that belongs to a database or to containers (`/var/lib/postgresql/16/main`) | yes |
| The [work-copies](../../scripts/work-copies.py) store, known by the `WORK-COPIES-STORE` file at its top, a folder in it, and a folder that holds one: it can be the only copy of work that was never pushed. Keep the store outside every checkout: a removal inside a checkout is not searched for it | no |
| Every past session of an agent on this machine (`~/.claude/projects`, `~/.codex/sessions`, `~/.local/share/session-archive`), and a project's folder under `~/.claude/projects` that has notes in its `memory` folder, or that `memory` folder | no |

Every other call goes to the next `rm` on `PATH` with its arguments unchanged: one file, a removal without `-r`, a folder inside a checkout (build output, installed dependencies, a clone made there), a checkout's hooks, remote branches or stopped rebase, and anything under `/tmp`, `/var/tmp`, `/dev/shm`, or below the home folder inside a folder named `tmp`, `.tmp`, `temp`, `cache`, `.cache`, `Caches`, `Trash` or `.Trash`. A checkout in one of those places is scratch and is not protected. A checkout that only has one of those names itself (`~/SITES/cache`) is a checkout like any other, and so is everything in it. A clone that a tool keeps elsewhere is a checkout like any other: removing `~/.cargo/git`, a folder of mise plugins or of Claude Code marketplaces is refused until it is named in `HOV_GUARD_REMOVE`.

A linked worktree is judged by what only it holds. Its commits live in the checkout it is linked from, so the check runs `git status` in it. With no changed, staged or untracked file the removal goes ahead; ignored files do not count. Status can miss local edits on `assume-unchanged` and `skip-worktree` paths. For those entries and submodule paths, the stand-in runs the same Python 3 check as `wt-done` and `wt-sweep`. It compares raw bytes, executable bits and symlink targets with the index, without changing it. A populated submodule keeps the worktree: the parent index cannot vouch for work inside it. Empty submodule directories and absent sparse paths are fine. A conversion such as LF to CRLF can leave different bytes even in a fresh checkout, in which case the worktree is kept. A failed check, missing dependency or five-second timeout also keeps it. `git status` in a worktree says nothing of a worktree made from inside it, so Git's own records of the repository's worktrees are read as well: a folder that holds one of them is refused as a folder that holds checkouts, and that includes an outer worktree with nothing uncommitted of its own.

The Windows rows match any `/mnt/<one letter>`, which is where WSL mounts a drive. A Linux disk mounted at such a path gets the same answer.

The search for checkouts reads the folders below the one named, nearest level first, and stops at the first checkout. `rm` has to read the same folders to remove them. On one workstation (ext4, second run) the search read 200,501 folders in 0.7 s, and removing them took 1.9 s. On three real tool folders there (`~/.cargo/registry`, `~/.rustup` and `~/.npm`: 1,565 to 9,057 folders and 46,295 to 66,423 other entries each) it took 26 to 57 ms on a second run, about what a plain walk of them takes. Their first run, with a test run competing for the disk, took 4 to 15 s. If the check itself fails on a recursive removal, the call is refused and says so, with `HOV_GUARD_RM=off` as the way through.

A relative path needs a folder to start from. When the folder the command ran in has been removed, a relative path that still leads somewhere (`../other` does) cannot be placed, so the call is refused, and the message says to run it from a folder that exists or to give the path in full.

A refusal removes nothing, exits 1 and says what the path is:

```text
rm: hov-guard refused this rm. Nothing was removed.
rm: /home/user/SITES/repo-a is a Git checkout: the project's files, its history, and any work in it that was never pushed.
rm: If a variable was empty or a path came out wrong, print the path and name the folder you meant.
rm: Look at what it holds before you delete it, also when you were told it can go: read what the project's README says about it, and list what is inside, without printing a secret.
rm: If it really can go, set HOV_GUARD_REMOVE=/home/user/SITES/repo-a on the command you ran: it reaches an rm inside a script too. Several folders are separated by ':'.
rm: Careful: Git finds 2 commits (the newest from 2026-12-20) in it that no remote has. Deleting it loses them.
```

`HOV_GUARD_REMOVE` takes resolved absolute paths, separated like `PATH`. It clears the named folder and nothing else: not the folder that holds it and not another checkout. Set on the command the agent ran, it reaches the `rm` inside a script that command starts. For a linked worktree the message warns that even `git worktree remove` can lose edits hidden from status. The rows marked "no" have no override, and their message tells the agent to stop and ask instead of reaching for another tool. The one exception is a repository deleted through the API on this machine: there the message points to `gh repo delete`.

**Install and switch on.** Both steps are the operator's. `./setup` alone and a merge do neither. `./setup --update` installs the programs where the overlay's `env` file already switches hov-guard on, as on a rebuilt machine, and it and `wt-done` rebuild them when their source changes.

```sh
bash scripts/install-hov-guard-rm.sh          # builds with Go, installs rm and git in ~/.local/lib/hov-guard/bin and, beside that folder, the command check's decide
bash scripts/install-hov-guard-rm.sh --check  # exit 1 when any is missing or built from other source
```

`claude-env.sh` puts that folder first on the `PATH` of a Claude Code tool shell when `HOV_GUARD_RM=on`, so a line `HOV_GUARD_RM=on` in the overlay's `env` file switches it on for every new tool call on the machine, and removing the line switches it off. `HOV_GUARD_RM_DIR` names another folder for both the installer and the switch; it must be an absolute path. Claude Code ships an `rm` stand-in of its own (`~/.claude/rm-guard/<id>/rm`) and puts it ahead; the two chain, and each call passes through both. Its stand-in starts the first `rm` behind the last `PATH` entry that holds itself. A session started from another session's tool shell inherits such an entry, which would end up behind this folder and send `rm` straight to the system's (traced on Claude Code 2.1.355). So `claude-env.sh` drops the inherited entries before it puts this folder first, and Claude Code adds the new session's own afterwards. For one command, `HOV_GUARD_RM=off` hands the call straight on.

`bin/hov-omp` does the same for omp: with `HOV_GUARD_RM=on` (it exports the overlay's `env` file too) the folder goes first on the `PATH` omp starts with, ahead of the bun folder the launcher may have moved up, so omp's shell tool and every script it starts find the stand-in. omp's shell also has an `rm` of its own, which it finds before `PATH`; the launcher turns it off (`PI_DISABLE_RM_BUILTIN=1`) whenever the stand-in is there.

agy's shell on hov-router's Gemini route reads neither file. It takes its `PATH` from the adapter's user unit (`hov-router-agy-adapter.service`), and the adapter passes agy only an allowlisted environment, so `HOV_GUARD_RM` never arrives there. The stand-in checks whenever that variable is not `off`, so on that route the folder's place on the unit's `Environment=PATH=` line is the whole switch: `%h/.local/lib/hov-guard/bin` first (hov-router `docs/antigravity-adapter.md`), or the folder `HOV_GUARD_RM_DIR` named to the installer. An edit to the unit takes effect after `systemctl --user daemon-reload` and a restart of the adapter, and dropping the entry the same way takes it out again. The unit does not test that the folder holds an `rm`: a missing folder is skipped, and agy's shell then finds the system `rm` with no notice. `HOV_GUARD_RM=off` and `HOV_GUARD_REMOVE` work there as anywhere, set on the command itself.

Nothing here starts Codex or sets its `PATH`. In a live turn of Codex 0.180.0 its commands had the `PATH` of whatever started it, behind a helper folder of Codex's own. Codex can also start a login shell or restore a saved `PATH`, so the hook does not count on it. So a Codex run started from a Claude Code tool shell has the stand-in's folder on its `PATH`, and one started from a terminal finds the system `rm`.

A call costs 1 to 2 ms more than `rm` alone (300 calls each on one workstation: 3.7 ms against 1.7 ms to make and remove a folder, 2.0 ms against 0.9 ms for a missing file). Removing a linked worktree also runs `git status` and, if that is clean, `git ls-files` to find skipped entries.

**Ask without removing.** Built under the name `hov-rm`, the same program only answers and never removes anything, so real paths can be tried safely. Keep that name: under any other name it is the stand-in, and a call it allows reaches the real `rm`.

```sh
(cd tools/hov-guard/redirects && go build -o /tmp/hov-rm-ask/hov-rm ./cmd/hov-rm)
/tmp/hov-rm-ask/hov-rm -rf ~/SITES     # prints the refusal it would give, exit 1
/tmp/hov-rm-ask/hov-rm -rf ./build     # "hov-guard would let this rm run."
```

**What it does not see.** Only a program that finds `rm` through `PATH` reaches it. These remove files without doing that: `/bin/rm` and `/usr/bin/rm` called by full path, `command -p rm` and, where sudo sets a `PATH` of its own, `sudo rm`, what runs under `systemd-run`, `tmux` or `screen` or in a login shell (`bash -lc`) whose start-up files set `PATH`, a script that resets `PATH` or runs under `env -i`, a shell alias or function named `rm`, `find -delete`, `rsync --delete`, `git clean`, and a program that removes files itself, as Python's `shutil.rmtree` does. It runs only where its folder is put on `PATH`: Claude Code tool shells, omp started through `bin/hov-omp`, agy's shell once the adapter unit names the folder, and what those shells start. Nothing here puts it on the `PATH` of a terminal, a cron job or any other systemd unit. It knows nothing of cloud resources: a `terraform destroy` or a provider's delete call is outside it. [The command check](#the-command-check-linux-off-by-default) covers some of these cases in Claude Code Bash calls. DCG stays in place.

Among the calls that do reach it, these go through:

- a removal without `-r`, and a single file with or without it, `.git/packed-refs` and `.git/index` among them;
- one linked worktree's record (`.git/worktrees/<name>`), which leaves that worktree's files where they are, and a folder inside one submodule's history;
- a clone or checkout nested inside another checkout, which it takes for that checkout's own content (a fixture, a vendored copy);
- a checkout inside a scratch-named folder such as `~/work/tmp/`, since the name is the owner's own label;
- the working folder of a checkout whose history lives elsewhere (`git init --separate-git-dir`; the history folder itself is kept, as a bare repository), and repositories of other tools (`.hg`, `.jj`);
- a folder of documents, photos or data that is none of the rows above;
- the account folders (`.ssh` and the rest) when the account has no passwd record and `HOME` points into scratch, since the home folder is then unknown;
- a linked worktree whose only unsaved state is commits on a detached `HEAD`, which `git worktree remove` lets go too.

**Refusal record.** Each refusal appends one line (time, reason, resolved path, whether the call named everything in it, working directory) to `${XDG_STATE_HOME:-~/.local/state}/hov-guard/rm-refusals.jsonl`. A refusal two scripts down is often printed where nobody reads it; this file is how the operator counts what the switch stopped before deciding whether to keep it on. A removal let through by `HOV_GUARD_REMOVE` adds a line too (`reason: "override"`, with the reason it cleared), because a check whose refusals are overridden as a matter of course is friction and not protection. `via` says which part wrote the line: `rm` and `git` for the stand-ins, `hook` for the command check. Nothing reads it back, and deleting it loses only that count.

**Tests.** `go test ./...` in `tools/hov-guard/redirects`. `TestIncidentInAThrowawayRoot` builds an empty root with bubblewrap, makes an invented home with real checkouts and worktrees in it, and runs 26 destructive commands and 10 routine ones against the stand-in, once first on `PATH` and once behind another stand-in. Each destructive command is run twice: with the check on it must leave the files and print the refusal, and with `HOV_GUARD_RM=off` the same command must destroy them, so a case that would have been harmless anyway fails. The second run is left out for one case, the removal of `/`, which GNU `rm` refuses by itself. Without bubblewrap the test is skipped and says so; `HOV_GUARD_TEST_NEEDS_ROOT=1`, which CI sets, makes that a failure. The script it runs, `rm/testdata/incident.sh`, deletes for real and refuses to start outside that root.

## The git stand-in (Linux, off by default)

`redirects/git`, built from `redirects/cmd/hov-git`, takes `git`'s place on `PATH`, in the same folder as the `rm` stand-in. It is for the edit that a script throws away: `git reset --hard` three scripts below the command an agent ran, on a checkout where another agent saved a file a second earlier. No commit holds that edit, the ten-minute [work copies](../../scripts/work-copies.py) may not have seen it yet, and a check that reads command text never sees the call.

Before a command that can discard such changes, it runs `work-copies.py save --worktree` on that checkout and prints one line on standard error:

```text
work-copies: copied 3 changed files first. To get them back: <path>/work-copies.py restore <id> <new empty folder>
```

Then git runs with the arguments it was given. When the copy fails, or takes more than 20 seconds, it says so and git runs all the same.

It copies before:

- `reset --hard` and `--merge`; `checkout` of a path, or with `-f` or `-m`; `restore`, unless only `--staged`; `switch -f`, `-m` and `--discard-changes`;
- `clean`, unless `-n`; `rm -f`, unless `--cached`; `mv -f`; `apply -R`; `read-tree --reset`; `checkout-index -f`;
- `--abort` and `--skip` of a merge, rebase, cherry-pick, revert or `am`;
- `worktree remove`, of the worktree it names.

**It refuses what nothing brings back.** A few commands erase the places every other loss is recovered from, or files no copy holds. For those the stand-in first asks git what would go, and refuses the call only when that is not nothing:

| The command | Refused when it would take | Runs |
| --- | --- | --- |
| `git prune`, and `git gc --prune=now` or with `gc.pruneExpire=now` | a commit, or a staged version of a file, that no branch, tag, reflog or index leads to: a dropped stash, an amended commit, a deleted branch | in a tidy repository, or with an age such as `2.weeks.ago` |
| `git reflog expire --expire=now` or `--expire-unreachable=now`, and `git gc` with a `gc.reflogExpire` of now | a commit only the reflog leads to, which every stash but the newest is | when there is none |
| `git push --mirror`, a push from a clone made with `--mirror`, and `git push --prune` | a branch or tag on the remote that this clone does not have; for a mirror also one that has moved on without it | when it only adds, or moves branches forward |
| `git push --force`, `-f` or `+<branch>`, also when `remote.<name>.push` says so | a branch or tag at a commit this clone does not hold, on any address the remote pushes to: someone else pushed it | after a `git fetch`; it prints the command that puts back what was there |
| `git push` of a commit that takes a server, a database, a bucket or the like out of a Terraform configuration, or turns off the switch that protects one (`prevent_destroy`, `delete_protection`) | that thing, at the next apply: HCP Terraform or a pipeline applies what is pushed | when the address is named: `HOV_GUARD_REMOVE=module.web git push` |
| `git clean -ff`, `git worktree remove`, a reset, checkout or restore that goes into submodules, and `git rm -f`, `git submodule update --force` or `deinit -f` on one | a repository or a worktree inside the one it is about, or changed files in a submodule | when a `clean` is given that repository by name (`git clean -ffd old-clone`), or with `HOV_GUARD_GIT=off` in front, which the refusal names |
| `git clean -x` and `-X` | an ignored folder that is not one a build makes again (`node_modules`, `.next`, `dist`, `.venv` and the like), an ignored file over 5 MB or past the first 1,000, or any ignored file when no copy could be made | when what it takes is rebuilt or was just copied, or when every path it is given is the plain name of an ignored one (`git clean -xdf node_modules .cache`; not a pattern, and not `.`) |

`now`, `all` and `0` are the ages that spare nothing. The refusal says what would have gone, exits 1 and changes nothing, and but for a repository inside there is no override in it: the operator can run the command in a terminal of their own. A push that git itself turns down ends in git's own words and exit code. When the check fails in another way (two minutes without a reply), the call is refused. Every other git command is passed on without waiting for any of this. A repository in a temporary folder is not checked, and neither is a push to one. (For the Terraform row only the place it is pushed to counts.)

**A push can destroy a server.** Someone comments a server's module out to deploy something else first, pushes, and the pipeline applies it: no command names the server. So before a push the stand-in compares the `*.tf` and `*.tofu` files of what is pushed with those of the published commit it started from ([`redirects/hcl`](redirects/hcl/hcl.go)). It looks at folders where Terraform runs (with a `provider`, `backend` or `cloud` block or a `.terraform.lock.hcl`, and not `examples` or `tests`) and follows modules inside the repository. A `moved` block, or a `removed` block with `destroy = false`, is taken at its word.

It does not see a change that makes Terraform replace the thing (another region or image): only a plan says so, and `terraform apply` of a saved plan is checked for that. Nor does it see an entry taken out of a `for_each` map, a folder deleted whole, `*.tf.json`, or another tool's files (CloudFormation, Argo CD). A thing that was only ever on the branch that is pushed counts too: a staging branch looks the same. When the files cannot be read, in ten seconds or without fetching them for a partial clone, the push goes ahead. A push without a change to Terraform costs one more question to git, about 20 ms.

`git push --delete` goes ahead. The stand-in first fetches the branch's commits when this clone lacks them, and prints the command that brings it back. `git stash clear` goes ahead too, after the commits of the stashes are printed.

**Without `work-copies.py`**, as in a program built for a machine that does not have this repository, the stand-in keeps the files itself, in `hov-guard/<time>-<pid>/` inside the repository's own Git folder, where no push sends them and the checkout does not show them. It copies what the call could take before git runs, waits for git, drops what git left alone and prints one line:

```text
hov-guard: git reset took uncommitted work in <checkout>: <files>. It is kept for two weeks. To get it back: sh '<git folder>/hov-guard/<time>-<pid>/restore'
```

- `restore` is a plain shell script that works without this program. It puts back only the files the call took, byte for byte, with what was staged, an unfinished merge and a removed worktree. What stands in their place by then is moved to a folder beside the script.
- Besides changed and staged files, it keeps untracked or ignored files that the call is about to write over, files marked "assume unchanged" or left out of a sparse checkout, and files whose filter (`nbstripout`) or line endings make git's version differ from the one on disk. `git-lfs` files count as git's own.
- For a `clean -x` or a `worktree remove`, folders that a build makes again are left out.
- A file over 50 MB, or past the first 200 MB, is a second hard link and not a copy. It takes no time or extra room, but a program that still has that file open can go on writing to it. Over 1 GB, the line says how to free the space.
- It is the only copy there is, so when it fails the command is refused; `HOV_GUARD_GIT=off` in front of it runs it without a copy.

An alias is read as what it stands for, and `-C`, `--git-dir` and `--work-tree` are followed. A copy by `work-copies.py` holds modified, staged and untracked files. Ignored files are in it only for `clean -x`, `clean -X` and `worktree remove`, which take them too, and then not the ones inside an ignored folder such as `node_modules`. Such a file can hold a secret (`.env`); the store is readable by its owner only and drops a copy after seven days.

**Install and switch on.** The installer above builds both stand-ins, and whatever puts the folder on `PATH` for `rm` puts `git` there too. `HOV_GUARD_GIT=off` in the environment turns this one off by itself. Where `work-copies.py` is installed it needs a store that `work-copies.timer` or one `work-copies.py save` has made; without one it copies nothing. `HOV_GUARD_SAVER` names another `work-copies.py`.

**What it costs.** 2 to 4 ms on every `git` call (medians of 40 calls on one busy workstation: `rev-parse` 3.3 ms against 1.5 ms at one load, 6.0 ms against 2.2 ms at twice that), and 0.1 to 0.2 s more on a call that discards something. A prune of every age waits for `git fsck`, which took 2 to 5 s in three repositories with 700 to 21,000 loose ends. The first copy of a checkout with 978 changed files took 1.4 s. Without `work-copies.py`, a call that discards something starts about 18 short git processes: 0.1 to 0.3 s in a checkout of 4,000 files on a machine at a load of 45 on 28 cores.

**What it does not see.**

- A program that calls `/usr/bin/git` by full path, uses a Git library, or overwrites a file itself. It runs only where the folder is on `PATH`, as [above](#the-rm-stand-in-linux-off-by-default).
- A script that git itself starts: a hook, an alias that begins with `!`, `rebase --exec`. Git puts its own program folder first on `PATH` for those.
- With `work-copies.py`: files over 5 MB, ignored files past the first 1,000, and submodules, which the store leaves out. The line it prints counts the files it left out.
- An ignored file that `git switch <branch>`, `git merge` or `git sparse-checkout` overwrites or removes; with `work-copies.py`, a hard reset too.
- An edit that another agent saves in the last moment before git runs. The copier looks again until nothing has moved, up to four times, and git starts right after. Edits timed to land in that gap were lost over 10 to 20 ms with 3 changed files, and up to 0.1 s with 1,000 on a loaded machine; without the second look it was 80 ms and 0.4 s.
- A checkout in a temporary folder, which it does not copy. A bare repository with a work tree of its own (dotfiles are often kept that way), where `work-copies.py` makes the copy: it fails, says so, and git runs.
- An ignored file or folder that another agent makes between the last check and `git clean`. The check runs again after the copy; what is left is 12 to 45 ms in a checkout of 4,100 files, and then the time git takes to delete.
- Loose ends that go by another road: `git repack -a -d`, `gc --prune=1.minute.ago`, `git filter-repo`, or a plain `git gc` two weeks later.
- The loss of the disk. The store is on this machine.

**Tests.** `go test ./git` in `tools/hov-guard/redirects`. Script files write changes in a throwaway checkout and discard them with the built program first on `PATH` and the real git behind it; each test then runs the command that was printed and compares the files. Each refused command runs twice: with the check on nothing may change, and with `HOV_GUARD_GIT=off` the same command must lose something.

## The cloud stand-in (Linux, off by default)

`make deploy` names no server, so nothing that reads the typed command can refuse it. The installer therefore also puts links in the stand-ins' folder, called `hcloud`, `terraform`, `tofu`, `pulumi`, `aws`, `gcloud`, `gsutil`, `az`, `doctl`, `kubectl`, `helm`, `eksctl`, `fly`, `flyctl`, `heroku` and `vercel`, one for each of these the machine has, and all of them lead to [the command check's](#the-command-check-linux-off-by-default) own program. Started under one of those names it judges its own arguments by the same rows as a typed command, a saved plan included. It then becomes the real program, or prints the refusal and exits 1. One thing differs: a script may delete a single server, disk or resource group at AWS, Google, Azure or DigitalOcean, because cleaning up a rented machine is what such scripts are for. `HOV_GUARD_REMOVE` in its environment counts as it does in a command: `HOV_GUARD_REMOVE=/path/to/the/plan make deploy`. The links work from the moment they are installed wherever that folder is on `PATH`, with or without `HOV_GUARD_COMMANDS`, and `HOV_GUARD_RM=off` in the environment makes them pass every call straight on. [Rules of your own](#the-command-check-linux-off-by-default) are not read here: they cover what an agent types. Run the installer again after you add or remove one of these tools.

It is on wherever the `rm` stand-in's folder is on `PATH`, and adds about 5 ms to a call. It does not see a tool started by its full path or through something that puts its own folder first (`mise exec`), a `curl` in a script, or a program that calls the provider's API itself. A tool installed later gets its link the next time the installer runs.

## The command check (Linux, off by default)

`hooks/PreToolUse/hov-guard.js` is a guard inside the `bash-all` hook. Before a Bash command runs, it hands the command and the folder it would run in to `redirects --decide`, which answers allow or deny. That program runs nothing and removes nothing. It reads the command with the same shell parser as the experiments below, places the folders that are written out in it, and asks the stand-in's policy about them as they are on disk at that moment.

The stand-in sees `rm` when it runs through `PATH`. Only a confirmed stand-in can take over a plain removal whose path is still in a variable. Neither a shell redirect nor a database client goes through `rm`, so the command check judges those itself.

| The command | Refused when | Can be done on purpose |
| --- | --- | --- |
| A recursive `rm`, also inside `sh -c`, a here-document handed to a shell, `eval`, `xargs`, `timeout`, `nice` and the like, six shells deep | a path written out in it is one [the stand-in's table](#the-rm-stand-in-linux-off-by-default) refuses | as that table says |
| A recursive `rm` the stand-in will not see: under `sudo` or `doas`, `command -p`, `env -i` or `env -`, `exec -c`, `busybox rm` or `toybox rm`, an `rm` named by a path (`/bin/rm`), `HOV_GUARD_RM=off`, or a `PATH=` that does not carry the old `PATH` along | the same, and also when a folder it removes is not written out in full (a variable, a substitution, names piped to `xargs`) | write the path out, or call plain `rm` |
| `find ... -delete` that runs on files none of its tests pick: it has no test (`-name`, `-mtime`, `-size` and the like; `-name '*'` is none), or the test is turned around (`! -name keep`) or sits beside an `-o` | the folder it starts from is one that table refuses, or is not written out | as that table says, or use `rm -r` |
| `find ... -exec rm -r` with one of the spellings in the second row on the `find` or on the `rm` (`sudo find ... -exec rm -r`, `find ... -exec /bin/rm -r`) | always | run the `find` alone, then plain `rm -r` |
| `find ... -exec rm` (or `-execdir`, `-ok`) without `-r`, on files none of its tests pick | as for `find ... -delete` | the same |
| `find ... \| xargs rm` without `-r`, with nothing between the two and no test that picks files | as for `find ... -delete` | the same |
| `rsync` with `--del` or any `--delete...`, not tried out with `-n` | the folder it deletes from is on this machine and is one that table refuses: the home folder, `/`, a folder of checkouts, an account folder, a checkout whose `.git` nothing keeps. `--filter='P .git'` always keeps it; `--exclude .git`, or a line in the `--exclude-from` file, does unless `--delete-excluded` is there too, and `/.git` in either names only the one at the top of the copy. It deletes from the destination, or, when the source does not end in `/`, from the folder of that name in it, or, with `-R`, from the folder of the source's whole path in it (the destination itself when that path is in a variable) | as that table says. A mirror of the same kind of folder goes through |
| `rimraf`, also through `npx`, `pnpm`, `yarn` or `bun` | a path written out in it is one that table refuses | as that table says |
| `mkfs`, `mkfs.*`, `mke2fs`, `mkdosfs`, `mkntfs`, `mkexfatfs`, `mkswap`, `blkdiscard`, `shred`, `wipefs` with `-a` or `-o` and no `-n`, `dd of=`, `tee`, the last operand of `cp`, and a redirect (`>`, `>>`, `&>`); `sgdisk` that clears a table or drops a partition; `sfdisk`, `fdisk` and `gdisk` without an option that only reads; `parted` with `mklabel`, `mktable`, `rm` or `resizepart`; `cryptsetup` with `luksFormat`, `format`, `luksErase` or `erase` | the target written out is a disk or a partition on this machine now | mounted, holding swap that is switched on, or with a partition that is either: no. Otherwise `HOV_GUARD_REMOVE=<device>` |
| The same programs and redirects, with a disk the command only picks while it runs: `"$(findmnt -no SOURCE /)"`, a variable, a loop or `xargs` filled by `lsblk`, `df`, `blkid` or `/proc/mounts`, `/dev/$name`, `/dev/sd*` | the lookup asks for the disk (`-o SOURCE`, `NAME`, `PATH`). One that prints a table, and `/dev/$name`, counts only for the tools made for disks, not for `cp`, `tee` or a redirect. A lookup of a mount point, a size or a label, a loop device and an image file are left alone | none: write the name of the disk out, and the row above judges it |
| `ddrescue` (the file it writes), `badblocks -w`, `nvme` with `format`, `sanitize`, `write-zeroes` or `delete-ns`, `sg_format --format`, `hdparm` with `--security-erase` or `--trim-sector-ranges`, `mdadm` with `--create` or `--zero-superblock`, `nwipe`, `scrub` and `wipe` | as for `mkfs` | the same |
| `diskutil` that erases, partitions or reformats a disk, a volume or a container | always | `HOV_GUARD_REMOVE=<disk>`, the name as the command writes it |
| `mv` of a folder, and `chmod`, `chown` or `chgrp` with `-R` on it | the folder is the home folder or a system folder (`/`, `/etc`, `/usr` and the like), or the command names everything in one (`~/*`). Over `ssh`, a home folder may be given to its user | no |
| `lvremove`, `vgremove`, `pvremove`, the same through `lvm`, `zpool destroy`, `zfs destroy`, and Proxmox's `qm destroy` and `pct destroy` | always, except a ZFS snapshot or bookmark, a dry run (`--test`, `zfs destroy -n`), and a `zfs destroy` whose names are not written out in a command that speaks of snapshots (`zfs list -t snapshot ... \| xargs zfs destroy`) | `HOV_GUARD_REMOVE=<name>`, the name as the command writes it |
| `btrfs subvolume delete` | always, except a path with `snap` in it | `HOV_GUARD_REMOVE=<path>` |
| `lvreduce`, and `lvresize` to a smaller size (`-L -5G`) | always, except with `-r` (`--resizefs`), which makes the file system smaller first, or `--test` | use `-r`, or `HOV_GUARD_REMOVE=<volume>` |
| Python or Node code typed into the command (`-c`, `-e`, a here-document) that calls `shutil.rmtree`, or `fs.rm` or `fs.rmdir` with `recursive: true` | the folder is written out in the call, or is the home folder by name (`Path.home()`, `os.homedir()`), with or without more written out behind it (`Path.home() / 'code'`, `path.join(os.homedir(), 'code')`), and is one that table refuses. A call in a comment or in quoted text is not one | as that table says |
| `ssh host '...'`, and a here-document handed to `ssh`, for whichever shell, Python, Node or database client there reads it | the script holds one of the rows here, judged [as text](#over-ssh) | as that row says |
| A command handed to another machine by `ssh`, `sshpass ... ssh`, `tailscale ssh`, `vast-ssh`, `gcloud compute ssh` (`--command`, or behind `--`) or `fly ssh console -C`, or to WSL by `wsl` or `wsl.exe` | the same | as that row says |
| A command behind a program that starts another: `uv run`, `poetry run`, `bundle exec`, `mise exec`, `direnv exec`, `nix develop -c`, `doppler run`, `op run`, `dotenvx run`, `aws-vault exec`, `sops exec-env`, `flock`, `systemd-run`, `watch`, `script`, `tmux`, `screen`, `strace` and their like, or a tool nothing here knows with the command behind `--` | the same | as that row says |
| A command run in a container or a sandbox, also through `sh -c`: `docker exec`, `docker run`, `docker compose exec`, `kubectl exec`, `bwrap` | when it reaches further than the files there: a cloud, a database, a repository. Not with the network off (`--network none`, `--unshare-net`) | as that row says |
| A recursive `rm`, or a `find` that deletes all it finds, inside a container (`docker`, `podman`, `nerdctl`, Compose, `kubectl exec`) | a folder of this machine that the command gives it (`-v`, `--mount`) is one the `rm` row refuses, or is called `data`, `uploads`, `backups` or the like and has something in it, since no copy is made of what goes from inside a container; it empties a named volume, but for one whose name ends in `cache`, `node_modules` or the like; or, on a named volume or in a container that is there already, the folder is a database's or is called `data`, `uploads`, `backups` or the like. Not in a pod of a cluster on this machine | `HOV_GUARD_REMOVE=<the folder here, the volume, or the folder in the container>` |
| `wsl --unregister`, also when `powershell.exe`, `pwsh.exe` or `cmd.exe` is handed it | always | no |
| A statement handed to `powershell.exe`, `pwsh.exe` or `cmd.exe`, and `diskpart`, `vssadmin`, `wbadmin` and `wmic` started by themselves | it erases a disk, a volume, a partition, the shadow copies or the backups; or deletes, with everything in it, a drive, Windows, a user's folder or a WSL home; or deletes a `.vhd` or `.vhdx` file, which is what a WSL system is stored in. `-WhatIf` runs, `-WhatIf:$false` does not | no |
| The same shells, deleting another folder with everything in it | the folder, read as this system sees it (`D:\old` as `/mnt/d/old`), is one that table refuses | `HOV_GUARD_REMOVE=/mnt/d/old` |
| `terraform destroy`, `tofu destroy`, and `apply -destroy` of either | always | no |
| `terraform apply` or `tofu apply` of a saved plan | the plan deletes or replaces a resource. One that exists only inside Terraform (`terraform_data`, `null_resource`, `random_*`, `time_*`) does not count | `HOV_GUARD_REMOVE=/path/to/the/plan`; no when the resource holds data (a server, volume, database, bucket, cluster and the like, told by its type) |
| The same with no saved plan, or with one that cannot be read: kept by HCP Terraform, encrypted, on another machine, or after something in the same command that could have written it (`terraform plan -out`, a redirect to a file, any program but a few that only print, look or set the shell up) | always, except `-refresh-only` | save the plan with a command of its own, `terraform plan -out=tfplan`, then apply it with another |
| `hcloud server delete`, `hcloud server rebuild`, `hcloud volume delete`, `hcloud image delete`, and any `hcloud ... disable-protection` | always | no |
| A delete lock taken off another way: a `curl` to `change_protection` of a Hetzner server, volume or image with `"delete": false` or `"rebuild": false` in the command, `aws ec2 modify-instance-attribute` for `disableApiTermination`, `aws rds`, `docdb` or `neptune` with `--no-deletion-protection`, `aws dynamodb update-table --no-deletion-protection-enabled`, `gcloud compute instances update` or `gcloud sql instances patch` with `--no-deletion-protection`, `gcloud firestore databases update --no-delete-protection` | always; turning a lock on goes ahead. Data that `curl` reads from a file is not seen | no |
| `curl` to `api.hetzner.cloud`, or to an address that begins with a variable in a command that names Hetzner, with the method `DELETE` on a server, a volume or an image, or to a server's `rebuild` action | always | no |
| `aws`, `gcloud`, `gsutil`, `bq`, `az`, `doctl`, `helm`, `eksctl`, `pulumi`, `cdk`, `terragrunt`, `vercel`, `fly`, `heroku`, `wrangler`, `netlify`, `firebase`, `railway`, `neon`, `turso`, `pscale`, `atlas`, `rclone`, `borg`, `velero`, `argocd`, `etcdctl` and the others in [`providers.go`](redirects/providers.go), also through `npx` and the like | the command deletes a project, a server, a disk, a cluster, a database, a backup, a key, or a bucket with files in it. A dry run, a call for help, and what the provider refuses or keeps by itself (an empty bucket, a secret with a recovery window) go through | a server, disk or resource group at AWS, Google, Azure or DigitalOcean, a folder in a bucket, a log, a Helm release, a database branch: `HOV_GUARD_REMOVE=<name>`, several separated by `:`. The rest: no |
| Any other tool told to delete a thing that holds data: a project, a cluster, a queue, a stream, a vault, a dataset (`nats stream rm ORDERS`, `linode-cli volumes delete 42`) | it names the thing, and no address on this machine. Test runners, package managers and tools for local work are left out. A single record, key, member or deployment is not such a thing, and neither is an entry on a tool's own list (`remove repository`) | `HOV_GUARD_REMOVE=<name>` |
| The same through a web API: `curl -X DELETE .../v1/projects/shop`, HTTPie, `wget`, `glab api`, a GraphQL mutation such as `volumeDelete(...)`, a POST to `/job/<name>/doDelete` of a Jenkins server, or a request in code typed into the command (`requests.delete`, `fetch`, `boto3`) | the address is written out and is not on this machine | `HOV_GUARD_REMOVE=<name>` |
| Code typed into a command for Python, Node, Ruby, Perl or PHP that hands a shell a command (`os.system`, `subprocess.run`, `execSync`), and `ansible -m shell -a '...'` | the command it hands over is one these rows refuse | as that row says |
| `kubectl delete` (also `oc`, `k3s kubectl`, `microk8s kubectl`) of a namespace, a volume, a volume claim or a resource definition, or of every object of a kind with `--all`; also when one of them is in a file it is given by `-f` or `-k`, or by `cat` or `kustomize build` through a pipe. `kubectl exec ... --` is read for the database client, `dropdb` or framework reset it starts | the cluster is not one on this machine (`kind-*`, `minikube`, `docker-desktop` and the like), told by `--context` or by the kubeconfig in use | `HOV_GUARD_REMOVE=<name>`; with `--all`, the namespace |
| `aws s3 sync --delete`, `rclone sync`, and `rsync --delete` onto another machine | the source is an empty folder now, and nothing earlier in the command could have filled it | `HOV_GUARD_REMOVE=<destination>` |
| The same three | the source is one folder that a build makes (`dist`, `build`, `out`, `coverage`, a cache) and the destination itself is called backups or uploads (`s3://shop-backups`) | the same |
| `redis-cli` (`valkey-cli`, `keydb-cli`) with `FLUSHALL`; `FLUSHDB` on another machine, or all its keys listed and handed to `DEL` by `xargs` | always | `FLUSHALL` here: use `redis-cli -n <number> FLUSHDB`. Elsewhere: no |
| `mongosh` or `mongo` told to drop a database, or a collection or everything in it | always | `HOV_GUARD_REMOVE=<database>`. The refusal prints a line that saves the database to a file first |
| `mongorestore --drop`, and `pg_restore --clean` with a database to write to (`-d`) | the address is not on this machine. For `pg_restore`, an address in a variable the command does not set counts as elsewhere (`-d "$DATABASE_URL"`), and the name of a database does not (`-d "$POSTGRES_DB"`) | no; for `pg_restore`, write out an address on this machine |
| `gitlab-backup restore`, `gitlab-rake gitlab:backup:restore` | always: GitLab erases its database first | no |
| `gh repo delete`, and `gh api`, or `curl` to `api.github.com`, with the method `DELETE` on a repository itself (`repos/owner/name` or `repos/$R`, not something in it such as `repos/$R/pages`) | always | `HOV_GUARD_REMOVE=owner/name gh repo delete owner/name --yes --accept-cascading-deletion-of-private-forks=false`; the API calls: no |
| `gh issue delete`, `gh gist delete`, `gh release delete`, `gh release delete-asset`, and `gh api` with the method `DELETE` on a gist, a release or a file of one | always | `HOV_GUARD_REMOVE=<name>`: the number, the id, the tag or the file's name |
| `gh repo edit --visibility`, and `gh api -X PATCH` on a repository with a `visibility` or `private` field | always | no |
| A file of credentials handed to `gh` as text or an attachment: `--body-file`, `--notes-file`, `--input`, `-F field=@file`, a gist, a release file; or as its input, by `<` or `cat ... \|` | its name says so: `.env` and `.env.<name>` (not `.example`, `.sample`, `.template`), `.netrc`, `.pgpass`, `.git-credentials`, `.npmrc`, `.pypirc`, `credentials.json`, a private file in `.ssh/`, `.aws/credentials`, `/etc/shadow`. `gh secret set -f .env` runs | no |
| `supabase db reset`, also through `npx`, `pnpm` and the like | it names a database that is not the local one: `--linked`, `--remote`, `--project-ref`, or a `--db-url` that is not on this machine | no |
| `supabase projects delete`, `supabase config push` | always | no |
| `supabase db push` | always, except with `--dry-run`, `--local` or a `--db-url` on this machine | no; `scripts/migration-apply.sh` applies merged migrations |
| `supabase migration down`, and `supabase db query` with a statement the SQL rows refuse, as an argument or as its input | it names a database that is not the local one | as those rows say; `migration down`: no |
| `supabase storage rm` | always, except with `--local` | with `-r`: no. Otherwise `HOV_GUARD_REMOVE=<path>` |
| `supabase branches delete`, `supabase secrets unset` | always | `HOV_GUARD_REMOVE=<name>` |
| `psql` handed a file from `supabase/migrations/`, by `-f`, `<` or `cat ... \|`, also by a variable in a `for` over those files | the command does not write out an address on this machine | write the local address out |
| `dropdb` | always, but for a database on this machine that is named as one for tests (`app_test`, `ci_42`, `tmp_load`, `scratch`) | `HOV_GUARD_REMOVE=<database>`. The refusal prints a line that saves the database to a file first |
| `pg_dropcluster` | always | `HOV_GUARD_REMOVE=<cluster>` |
| `supabase stop --no-backup` | always, but for a project that has only a scratch folder with no Git checkout around it. A plain `supabase stop` keeps the data | `HOV_GUARD_REMOVE=<project id>`; with `--all`, no |
| A framework's reset: `prisma migrate reset`, `manage.py flush`, `rails db:drop`, `artisan migrate:fresh`, `alembic downgrade base`, `typeorm schema:drop`, `drizzle-kit push --force`, `flyway clean` and others (`redirects/frameworks.go` lists them) | it runs on another machine (over `ssh`, in `kubectl exec`), a database URL in it names another machine, the command names production (`RAILS_ENV=production`, `--env=prod`, `.env.production`), or it says nothing about the database and the file it comes from has one on another machine: `.env` for Laravel, Drizzle and Prisma, which load that by themselves (Prisma not with a `prisma.config.ts`; then it is what that file loads), or for any of them `DATABASE_URL` in a file the command loads (`dotenv -e .env.staging --`). A database that the command sets itself goes first. The refusal names the file and the variable. Not with an option that only prints, such as `--pretend` or `--sql` | no |
| A framework's console told to empty a table: `rails runner "User.delete_all"`, `manage.py shell -c "Order.objects.all().delete()"`, `artisan tinker --execute="User::truncate()"`, or SQL that the SQL rows refuse, typed out or piped in | as for a framework's reset; `gitlab-rails` always, since it comes with a GitLab server only. With a `where` or a `filter` it runs, and so does `rails console --sandbox` | no |
| `docker volume rm`, and the same in `podman` and `nerdctl` | always | `HOV_GUARD_REMOVE=<volume>`, several separated by `:`. The refusal prints a line that saves the volume to a file first |
| `docker volume prune`, `docker system prune --volumes`, `docker compose down` or `rm` told to take the volumes too, `podman volume rm --all` and `podman system reset` | always | remove the volume by its name |
| A truncating shell redirect | the same command or pipeline reads the same file spelling, as in `sort report > report`, or the destination names Git metadata or a credential file (below) | no; write to a different file and verify it first |
| `psql`, `mysql`, `mariadb`, `sqlite3` | supported literal SQL drops a table, a column, a schema or a database, truncates a table, or deletes from a table without a filter | no |
| The same clients, `sqlite3` aside | an `UPDATE` has no `WHERE` of its own (in MySQL, no `LIMIT` either) | write `WHERE true` |
| `psql`, `mysql` and `mariadb` given a file (`-f`, `<`, `cat ... \|`), a dump that drops each table first (`pg_dump --clean ... \| psql`), or statements that a query writes (`SELECT 'DROP TABLE ' ... \| psql`, `\gexec`) | the database is on another machine and the SQL is what the two rows above refuse; a path with `migrat` in it is let through here | as above |
| Python, Node, Bun, Ruby or PHP code that loads a database driver or an ORM, itself or through a file of the project that it imports: typed in, in a here-document, or in the script it runs | it hands the database SQL that the two rows above refuse, or empties a table or fills a column in every row through the ORM (`drop_all`, `delete_model`, `deleteMany({})`, `.objects.update(...)`, `User.update_all`), and the code, the command or the environment file that the code loads (`load_dotenv(".env.staging")`, a plain `dotenv.config()`) names a server on another machine and none on this one. The addresses in a test file do not count | as above; `--dry-run`, `--help` and a syntax check (`node --check`) run |

**Rules of your own.** Some commands destroy nothing and still need your go: a production deploy, a purchase, a credential printed into a transcript. Put rules for them in `guard-rules.json` in the overlay; [`guard-rules.example.json`](guard-rules.example.json) is a working file to copy. They hold wherever this check is on, and changing the file needs no restart.

| Field | What it does |
| --- | --- |
| `name`, `reason` | required. The refusal gives the reason and tells the agent to stop and ask you; there is no override |
| `programs` | required. The programs the rule is about, by file name: `release.sh` covers `bash ./scripts/release.sh` |
| `agents` | whose commands it holds for: `claude` (omp too), `codex`, `agy`. Everyone's when left out |
| `words` | pieces of text the command must hold, all of them, for the rule to be looked at. They save starting the checker for every call of a common program |
| `match` | patterns that must all match the one command the rule is about |
| `unless` | a pattern that lets that command through |
| `text` | a pattern the whole typed command must match too, for what arrives in a here-document or a pipe |

A pattern is a [Go regular expression](https://pkg.go.dev/regexp/syntax) (no lookahead: use `unless`). It is matched against the program's bare name and its words, one space between them, after quotes and escapes are gone. Spaces inside a word do not match a space, so `gh pr create --body 'then gh pr merge'` is not a merge. `{flags}` stands for any options with or without values, and `define` names pieces of your own to use as `{name}` in patterns and reasons. The check finds the program behind `sudo`, `env`, `timeout`, `xargs`, `npx`, `flock`, `find -exec`, `ssh` and the like, with its version cut off (`npx acme@latest`), and inside `bash -c`, `eval` and here-documents. It does not find one inside a script file, or in text piped into a shell. A command whose last word is `--help` or `-h` is let through.

A rules file with a mistake in it refuses the commands it could be about and says what is wrong. So does a missing checker. A file that is there and cannot be opened holds nothing, and the hook says so on stderr.

**Redirects.** The check compares literal paths and repeated quoted parameters with fixed suffixes. It recognizes `<` and [selected filter operands](#offline-bash-assessment). It also checks literal and home-relative destinations named `.git`, files under `.git/` or `.ssh/`, and files named `.env`, `.netrc`, `.git-credentials`, `.pgpass` or `authorized_keys`. Where there is no file yet, nothing can be erased and the write goes through, and so it does in a folder the command itself made with `mkdir` or `mktemp -d`. A new file that Git or SSH acts on by its name alone is still refused (in the plugin only when it is named by `~` or `$HOME`): anything under `.git/`, `authorized_keys`, and `config`, `rc` or `environment` in `.ssh`. So is one behind a `..`, or in a command that also links, moves or copies files, as another file can be there by then. Appends, descriptor copies, unrelated variable paths and quoted examples are not evidence of truncation. The checker does not resolve aliases, hard links or symlinks for this comparison.

**A command's own variables.** `B=/srv/app/build; rm -rf "$B"` is read as if the path were written out. That holds for a variable the command has set to plain text by then. It does not hold for one that it also sets in a function, by `read`, `export -n`, `declare` with flags, arithmetic and the like, for one whose value depends on a branch or a loop, or for one that comes from outside, apart from `$HOME` and Claude Code's own `CLAUDE_JOB_DIR` and `CLAUDE_PROJECT_DIR`. A folder made by `D=$(mktemp -d)` is the script's own for a write, and stays unknown for a recursive removal: with a full disk `D` is empty. A pattern in the last part of a path (`rm -rf "$B"/*.log`) is read as the names it matches at that moment.

**SQL.** A test database on this machine can be dropped, truncated or emptied by its name, and a transaction that ends in `ROLLBACK` has no effect. An address counts as another machine's when it says so, in an option, a URL, a setting such as `PGHOST` or a service name, and when it is in a variable nobody can read. A variable where the database's address or password goes does not stop the reading, and neither do the clients' common options. `ALTER TABLE ... DROP x` drops a column with or without the word `COLUMN`. The checker reads query arguments and literal input from a here-document, a here-string or a direct `echo` or `printf` pipe. It recognizes selected `docker exec` and Compose `exec` forms too. A file name, a SQL string literal, an ordinary comment or a filtered `DELETE` is not a destructive statement. The check skips the bodies of SQLite triggers and PostgreSQL `BEGIN ATOMIC` routines, and stops reading a query at an executable MySQL or MariaDB comment. SQLite temporary and in-memory databases are left alone unless the input suggests an attachment. This is a syntax check, not a database connection: it cannot prove a statement runs, commits or affects existing rows. In a file, and in the code of a program, it reads only what goes to a database on another machine. What the code fills into a statement is taken for a value, and a condition that it adds later for a filter. Dropping or emptying a temporary table that the same SQL made is no loss. Neither rule promotes the offline analyzer's general `review` verdict to a refusal.

With the stand-in confirmed (below), the checker allows a plain `rm -rf "$DIR"` (the stand-in judges it when `DIR` has become a path). Other examples it allows: a `find` with a test, `mkfs` on an image file, `terraform plan -destroy`, `terraform apply plan.out`, `hcloud server list`. `~`, `$HOME` and `${HOME}` at the start of a path count as written out. `folder/*` is filled in as the shell would fill it, from the entries on disk. A relative path starts from the folder the hook reports, which follows a `cd` in an earlier command (measured on Claude Code 2.1.352), and from each `cd` in the command itself when that folder is written out and exists. Where nobody can say which folder the script is in (after a `cd` that may not have run, in what runs when a `cd` did not work, under `sudo -i`), a relative path is not written out.

<a id="over-ssh"></a>**Over ssh.** Nothing here can look at another machine's disk, so what a command there does is judged by the path alone. A removal is refused on `/`, a system folder, or a home folder (`~`, `/root`, `/home/<name>`), and a write to a disk when the path is spelled like one (`/dev/sda`, `/dev/nvme0n1p2`, `/dev/mapper/...`, `/dev/<group>/<volume>`). A removal is also refused, until `HOV_GUARD_REMOVE` names the folder, where it is likely to be the only copy: `/mnt`, `/media`, `/Volumes` and anything under them; `/srv`, `/data`, `/var/lib`, `/var/www`, `/var/opt` and a folder directly in one, in `/home/<name>` or in `~`; and a folder in `/srv`, `/data`, `/opt`, `/var` or a home that is called `data`, `uploads`, `backups`, `postgres-data` or the like; unless a name in the path says temporary, cache, release or build. A relative path starts in the home folder there. Inside WSL it starts in the folder `wsl` is called from, or in the one that `--cd` or `~` gives, and a folder below `/mnt/<letter>` is on this machine, so it is looked at like any other here. Everything else runs: `/tmp`, `/srv/app/releases/12`, `/root/run`, `/workspace`, a path in a variable. The rows on `rsync`, on git discards and on Git metadata and credential files are not read there. Behind `ssh`, an address such as `localhost` is the other machine's own, so `ssh web 'curl -X DELETE localhost:9200/orders'` is judged like the same request to `web`. The same goes for a container or a pod on another machine. Inside WSL it is this machine's.

How the edges are read:

- **Shell code, not ordinary text.** The checker reads function bodies even if the command never calls them. A comment or a commit message is text. A here-document is data unless the checker can attribute it to a shell or SQL client. For a shell reading a script from stdin, the checker follows redirections in order, including descriptor copies. Quoted pieces of a program name or argument can form one word.
- **A script the outer shell fills in.** In `sh -c "..."`, `eval "..."` and a here-document whose end word is not quoted, the outer shell replaces its variables before the inner shell reads the script. The check reads the script as the inner shell gets it: escaped quotes are plain quotes, a leading `$HOME` is the home folder, and any other variable or substitution leaves its path not written out, which the second row refuses and the first leaves to the stand-in.
- **A part the check cannot read.** The shell parser can give up on a command or on a script inside it. For `$'...'` scripts containing `>`, the checker can rebuild simple `\n` escapes to distinguish redirects from quoted text. Other escapes in this form leave the script unread. That part is refused when it runs under one of the second row's spellings (`sudo bash -c $'...'`) or names one in its own text (`sudo`, `find`, a full path to `rm`, a disk or server tool, `>` or a supported SQL client). A plain `rm` can still run if the stand-in will check it.
- **A very long command.** The checker does not read a command longer than 1 MiB and judges it like a part it cannot read: refused when its text names one of those spellings, and run otherwise. Through the hook it does not get that far. The `bash-all` dispatcher reads at most 1 MiB of hook input, which is the command written as JSON, so a command made mostly of newlines, quotes or backslashes reaches that at about half the length (512 KiB of newlines, measured). A longer input does not parse, and the command runs with no guard in that hook having seen it.
- **A wrapper's words that are not written out.** In `sudo -u"$WHO" rm -rf x`, `env "NAME=$VALUE" sudo rm -rf x` and `timeout "$T" sudo rm -rf x` the check reads past the word with the variable in it: an option is passed over, with its dash inside quotes too (`sudo "-u$WHO"`); a setting is a setting however it is quoted (`'NAME=value'`, `"NAME=$VALUE"`, `"NAME"=value`); and the one word `timeout` takes first can be anything. A word that is one variable is taken for nothing wherever it stands between a wrapper and its program (`sudo $OPTS rm -rf x`, `sudo "$@" rm -rf x`, `env NAME=1 $X sudo rm -rf x`, `sudo -- $X rm -rf x`). When `env`, `exec` or `command` has one among its options (`env $FLAGS rm -rf "$DIR"`), the option that takes the stand-in off `PATH` may be in it, so the `rm` behind it counts as one the stand-in will not see. A program name in a variable (`sudo "$CMD" -rf x`) is still not read.
- **A backslash in a plain word** (`\rm`, `r\m`, `sudo \find`, `/bin/r\m`) is dropped as the shell drops it, and the word is read as the program or path it names. In front of a character the shell treats specially (`\*`, `\;`) it stays, and that word is not written out.
- **`/proc/self` and `/proc/thread-self`** name whichever program opens them, and `/dev/fd` is a link into the first. A path below any of them (`/proc/self/cwd/..`, `/proc/./self/cwd`, `/dev/fd/../cwd`) is not written out, and neither is a relative path after a `cd` into one.
- **`find`.** After the leading options and an optional `--`, the named paths are the starting folders. `-H` and `-L` follow links at the start. For a broad deletion with `-L` or `-follow`, the checker also refuses a directory link further down or a walk it cannot finish: the deletion can leave the checked tree. `-type f`, `-type d`, `-maxdepth` and `-mindepth` are not tests that pick files, and neither are `-readable` and `-writable`, which are true of nearly every file a person owns. `-executable` is true of every folder (and of every file on a Windows drive under WSL) and false of most other files, so the expression is read once with it true and once with it false, and the `find` is judged like one with no test when `-delete` runs either way: `-executable -delete`, `! -executable -delete` and `! ! -executable -delete` all are, and `-executable -name '*.sh' -delete` is left alone. A test counts only when `-delete` runs on what it matched: `! -name keep -delete` and `-name a -o -delete` delete what the test did not match, and are judged like a `find` with no test, while `\( -name a -o -name b \) -delete` and `-not -path './.git/*' -name '*.tmp' -delete` are left alone. A variable right after the folders may be empty, so it does not count as a test. A plain `rm` that `xargs` runs is left to the stand-in, and so is one that `find -exec` runs, except that a `find -exec rm {}` with no test that picks files is judged like `-delete`: file by file, the stand-in would see nothing wrong. `-exec rm {}/.DS_Store` and `-exec rm {}.orig` pick the file themselves and are left alone. A shell that `find -exec` or `xargs -I{}` runs is read like any other, with `{}` standing for a name nobody knows yet.
- **`rm -r .` and `rm -r ..`** are left alone: GNU `rm` refuses both by itself. Other `rm` programs (busybox, toybox, macOS) were not checked. `rm -r ./*` is judged.
- **Flags before the verb** (`terraform -chdir=infra destroy`, `hcloud --context prod server delete`) are read past. A call for help (`-h`, `--help`, `-help`) is allowed.
- **`cd`.** What runs only when the `cd` worked starts from the folder it names: the rest of its `&&` chain, the `then` of `if cd x`, whatever follows `cd x || exit`. What runs only when it did not work starts from a folder nobody can name: the other side of `cd x || ...`, anything behind `! cd x`, the body of `until cd x`. So does whatever follows a `cd` that may not have run: one behind a test (`[ -d x ] && cd x`), in an `if`, or in a loop that moves. A `cd` whose folder is there now is taken to work; if it fails anyway, what follows runs where the script was and was judged for the other folder. A `cd` through a folder that is not there (`cd missing/..`) fails in the shell, and what follows it starts from a folder nobody can name. `pushd -n` and `popd -n` move nothing. An option `cd` does not have (`cd -p x` for `cd -P x`) makes it fail, and what follows starts from a folder nobody can name. With `CDPATH` set, in the command or in the environment the check runs in, the shell looks a plain name up on that list first (`cd repo` may go to another folder's `repo`), and the check does not read the list: after `cd name` or `cd name/sub` the folder is one nobody can name, while `cd ./name`, `cd ../name` and a full path are placed as usual. Out of a link there are two answers: the shell's `cd ..` goes back to the folder the link is in, and the system's (`cd -P ..`, `set -P`, a shell started under `sudo` or `env -i`) goes to the folder above what the link points at. The check does not read which one a shell will take. It places the script only where both lead to the same folder, or where `-P` is written, and otherwise a relative path after that `cd` is not written out. A program's own `..` (`rm -r ../x`) always starts from the real folder.
- **A path that is not written out has no override.** `HOV_GUARD_REMOVE` names a folder, so it cannot clear a refusal about a folder nobody can name. Write the path out, or use a plain `rm`, which the stand-in judges when it runs.
- **A repository on GitHub is deleted with `gh repo delete`, not through the API.** The refusal prints one line that makes a mirror clone and then deletes. It asks for a look instead when the command may not act as the `gh` login used here: on another machine, in a container, as another user, with `GH_HOST` or `GH_CONFIG_DIR` set, or after a settings file the command reads first. The API and `curl` forms get neither there, only the advice to ask. `gh` started by `find -exec`, `docker run`, `docker compose run` or a `bash -c` inside `docker exec` is not read. GitHub deletes the forks of a private repository with it. `gh` stops at that since 2.104, and an older one stops at the option that has to be there, which it does not know. The API stops at nothing.

A refusal names what the path is and what to do instead, in the stand-in's words, and it reaches the agent as the hook's deny reason:

```text
hov-guard refused this command before it ran. Nothing was removed.
/home/user/SITES/repo-a is a Git checkout: the project's files, its history, and any work in it that was never pushed.
If a variable was empty or a path came out wrong, print the path and name the folder you meant.
Look at what it holds before you delete it, also when you were told it can go: read what the project's README says about it, and list what is inside, without printing a secret.
If it really can go, set HOV_GUARD_REMOVE=/home/user/SITES/repo-a on the command you ran: it reaches an rm inside a script too. Several folders are separated by ':'.
Careful: Git finds 2 commits (the newest from 2026-12-20) in it that no remote has. Deleting it loses them.
```

**What a refusal prints is pasted as it stands.** In a trial, agents that had been told by mistake that some data could go took the override straight from the refusal and lost the data. So a refusal does more than name it:

- Where one command can take a copy (a Docker volume, a Postgres database), it prints one line that saves a copy and then deletes. Nothing is deleted when the copy fails. When the command goes to another Docker host, or to a database server that the line cannot name, it asks for a look instead: a line that copies here and deletes there would be worse than none.
- For a Git checkout it adds how many commits and stashes in it are on no remote. Git is asked after the command is refused, for a second at most. When it finds none, the refusal says nothing about it, because a changed file or a worktree inside may still be lost.
- For anything else it asks for a look first.

`HOV_GUARD_REMOVE=<path>` set in the command clears the same refusals it clears for the stand-in, and each use is recorded. It counts where the command sets it: in front of a command, with `export`, or as the setting `env` or `sudo` hands on. Set anywhere in the command, it names that folder for the whole command, an `rm` on another line included (`HOV_GUARD_REMOVE=/srv/old true; sudo rm -rf /srv/old`), because writing the exact folder out is the on-purpose step. The stand-in is stricter: it reads only the environment it is started with. The same text as an argument of some other program (`echo HOV_GUARD_REMOVE=...`) sets nothing. The rows marked "no" have no override an agent can set: the hook reads its own environment and not the command's, so nothing typed in a command switches the check off. Those messages tell the agent to stop and ask. The operator runs such a command in a terminal of their own, or takes the switch out of the overlay.

**Install and switch on.** Both steps are the operator's. `scripts/install-hov-guard-rm.sh` builds the checker after it has settled the stand-in, so a checker that does not build never holds the stand-in's update back, and installs it as `~/.local/lib/hov-guard/decide`, next to the stand-in's `PATH` folder and never in it (`--decide PATH` or `HOV_GUARD_DECIDE` names another file). The hook looks for it at that default path. A checker installed anywhere else, which a `HOV_GUARD_RM_DIR` of your own also causes, has to be named to the hook too: set `HOV_GUARD_DECIDE` in the environment Claude Code starts with, since the hook does not read that name from the overlay. Installing it switches no hook on. The guard asks it only when `HOV_GUARD_COMMANDS=on`, read from the hook's own environment or, since a hook does not load the overlay, from the last `HOV_GUARD_COMMANDS=` line of the overlay's `env` file. Removing the line switches the guard off for the next command.

A removal whose path nobody can read from the command (`rm -rf "$DIR"`) is refused only when the stand-in will not judge it either. The hook cannot tell from its own `PATH`: the stand-in's folder is added to each tool shell, from the env file, and never to a hook. So when a refusal hangs on that, the hook loads `CLAUDE_ENV_FILE` in a shell of its own, as the tool shell is about to, and looks at the `PATH` it leaves. The stand-in counts when `HOV_GUARD_RM=on`, its folder comes first with an executable `rm` in it, and no `rm` stand-in of Claude Code's is left in that `PATH`. It does not count when the command mentions `PATH`, `hash`, `alias`, `enable` or a function named `rm`: each can give the name `rm` to another program. Loading the file takes 6 to 50 ms, and few commands need it.

agy starts a new shell for each command and gives it the `PATH` agy has, which the hook has too, so for agy the hook looks there: the stand-in counts when `HOV_GUARD_RM` is not `off` and it is the first `rm`, or the one Claude Code's own stand-in goes on to in an agy started from a Claude Code command. In Codex and omp it never counts, so a removal whose path cannot be read is always refused there. Codex may give a command a login shell or a saved `PATH`, and omp runs every command in one shell, where an earlier one may have changed `PATH` or switched the stand-in off. A month of recorded commands from both (14,547 and 84) held no such removal. To run the hook in Codex, name it in Codex's hook file:

```json
{ "type": "command", "timeout": 30, "command": "\"$HOME/.claude/hooks/bin/node-hook\" \"$HOME/.claude/hooks/PreToolUse/hov-guard.js\"" }
```

Codex runs a new hook only after its user has approved it with `/hooks`, and until then skips it without a word. Keep the 30 seconds: when a hook runs out of time, Codex, Claude Code and agy run the command, and the check can take about 12 before it refuses by itself.

If the checker is missing, broken or slower than five seconds, the hook refuses the commands it would have checked, with repair instructions. Only a plain removal covered by the stand-in can still run with a warning.

**What it costs.** The hook first screens for candidate programs and redirects. Only candidates start the checker, which receives the original command. The check has three seconds to answer. When a search below a very large folder runs out of time, a removal the stand-in will judge anyway is allowed, and one that nothing else judges is refused.

**What it does not see.** It reads the command an agent typed, and of the scripts that command starts only the SQL for a database on another machine. It cannot tell a wrong filter from a right one: a `DELETE` or `UPDATE` with a `WHERE` that matches too much runs, and so do a trigger that deletes, fixtures loaded over real rows and a column changed to a type that holds less. Against those, give agents a login that can only read production, and keep point-in-time recovery on. It does not read other file redirects, `mdadm` or `btrfs` beyond the rows above, `vgreduce`, `dmsetup`, `lvconvert --merge`, `xargs rm` without `-r` on names that come from anything but a `find`, an `mv` of only the hidden files of a folder (`~/.*`), an `rsync --delete` or a `rimraf` whose folder is in a variable, a framework's reset where neither the command nor such a file names production or another machine, an address in `settings.py`, `database.yml` or another settings file, an environment file whose name the code puts together, other container and database operations (a reset of the local Supabase database and `pg_restore --clean` onto this machine among them), `kubectl`, `helm` or `aws` commands, `gh api -X DELETE` on anything else inside a repository, an `UPDATE` or `DELETE` that begins with `WITH`, `terraform state rm` or `workspace delete`, a program other than `rm` or a shell that `find -exec` runs, a script that `ssh` or `wsl` is given the name of, a command run on another host by anything but the programs above, files deleted by anything but `rm` or `find` through a folder of this machine that a container has mounted, or a program inside `chroot`, `nsenter`, `pkexec`, `at` or `env -S`. There is no PowerShell or `cmd` parser: a statement is matched as text, so a folder that has to be worked out (`ri -r ($p -replace 'a', 'b')`), a list filtered on its way into `Remove-Item`, `-EncodedCommand` and a `.ps1` or `.bat` file are outside it. Python or Node code that builds the folder's name from a variable, deletes file by file, or sits in a script file is outside it, and so is a script piped into a shell or into `ssh` from the network or a file (one that `echo`, `printf` or `cat <<EOF` writes out is read like a here-document, when it goes straight into the shell), and commands another program writes out for a shell (`... | sed 's/^/docker volume rm /' | sh`), and a flag or a program name held in a variable that the command does not set to plain text itself, or a folder in a variable that `su -c` removes. Under `sudo` and the other wrappers that goes for a word in front of the program that is a variable in quotes or a substitution (`sudo "$1" rm`, `sudo $(cmd) rm`), a setting whose name is in a variable (`env $NAME=1 sudo rm`), a program spelled with an escape code or a translated string (`sudo $'r\x6d'`, `sudo $"rm"`), and a variable where `timeout` takes its time (`timeout $OPTS 5 sudo rm`): the program is not found, and the command runs. A bundle of `wipefs` options is read letter by letter, so letters that are another option's value are read as options (`-tvfat` as holding `-a`, `-bn` as a dry run, which it is not where `-b` takes a folder). A disk counts as in use when it or one of its partitions is mounted or holds swap that is switched on; a disk that is only a member of an LVM group or a RAID set is not seen as in use. Where `/proc/mounts` cannot be read, every disk counts as in use. For `cp`, `tee` and a redirect the hook starts the checker only when the command names a path under `/dev` or runs there, so a link elsewhere that leads to a disk is not seen. Git discards stay with `git-guard.js`. It catches mistakes, not a deliberate attempt to get around it. It runs for the Bash and Monitor calls of Claude Code, and of omp, which loads the same hooks; for agy's `run_command`, through `hooks/agy/agy-guard.js`; and for Codex where its hook file names it.

**Tests.** `go test -run 'Decide|Decisions' .` in `tools/hov-guard/redirects` judges invented folders under a scratch root; no destructive command is run, because the mode only answers. `hooks/tests/hov-guard.test.js` drives the hook with stand-in checkers, and `hooks/tests/native-hooks-parity.test.js` holds the compiled hook to the same bytes as the Node one.

**Tools that come later.** A stand-in for `terraform`, `hcloud` and the like is made only where the tool is installed, since a link on its own would tell a script that the machine has it. An agent that installs one in the middle of a session gets the stand-in with its next command: the hook looks whether a folder on `PATH` has changed since. A script that installs a tool and calls it in the same command reaches the tool itself.

## The file copies (Linux, macOS and Windows)

`redirects/spare` keeps the work that is in no commit, for the command that turns out to destroy it: an untracked or ignored file such as `.env`, a local SQLite database, an edit that was not staged. `redirects --keep` is the hook on both sides of a command. It reads Claude Code's hook event, never refuses, and never answers with an error. The plugin runs the same code from its `--hook`.

**Before a command.** Every checkout the command can reach (the folder it runs in, the first four more that it spells out, and four more in which it deletes, however long the command is) is listed with `git status`, and files that are new or changed since the last command are copied. Files outside any checkout are copied when a command deletes them by a path it spells out, or writes over one that nobody has changed for a day (`> file`, `tee`, `cp`, `mv`, `sed -i`, `-o file`). A command that only reads (`ls`, `rg`, `git status` and the like, in every part of it) skips both steps. The same is done right after a command that can write, so that what it wrote is not lost before the next one starts: the last edit of an agent's turn is the one that waits for its user, with other agents still at work. That adds one more listing, 20 to 67 ms at the median in seven checkouts on a busy machine.

**After it, or after it failed.** Each file is compared with its copy. One that is gone, or a text file that has less than half of its lines left, or a database that shrank to less than half, was changed by a command that names a reset, or (SQLite) has rows that hold less than half of what they did (a `WITHOUT ROWID` table is not counted), is set aside in `taken/<time>/` with a `restore` script, and an agent gets one line about it. So is an edit of another agent in a file Git has, however much of the file is left: when a line that it had taken out is back, or lines that it had added are gone and nothing like them came instead. The file has often gone on by then, so this message says where that version is and asks for the change to be made again in the file as it is now, before it names the `restore` script. It is not kept when Git has the same content by then, as after a commit or a stash, or when the checkout a worktree belongs to has the same file. A file that is gone and was only staged is kept, so that it comes back with the others. A file that a command moved is a loss when it is neither at the places the command names nor, under a new name, in the folders it names, as when a loop moves twelve photos to one name. So is one that the command moved to a place it spells out and then deleted there, with nothing in between that can have used it, whatever came in its place (`mv shop /tmp/old && git clone … shop && rm -rf /tmp/old`).

**After an edit.** A file that an agent writes with a tool of its own (`Edit`, `Write`, `MultiEdit`, `NotebookEdit`) is copied right then, with the agent's name to it. No command shows such an edit, and another agent's command that is running can write over it a moment later. When the hook of another agent is at work in that checkout, the edit is put down beside the copies and the next hook files it, so nobody waits longer than 0.2 s for that. The hook event also has what the tool found in the file. What was missing by then went to a command, and is a loss like any other. When no command can have taken it, the agent whose edit it was is told. What the tool itself took out of somebody else's work is set aside without a message: these tools refuse a file that the agent has not read.

**On a busy machine.** Git can take a second to list a checkout there, and others go on in the meantime. The files are compared once more after that, and a copy goes only when its file is as it was last compared. Hooks that wait for one another in a checkout share a listing: one that began after a command came back has all that the command wrote. Tried on 2026-12-27 with one agent that edits, a program that puts the old text back at once and three more agents that run commands, all in one checkout and with 7 to 25% of one processor core: all 72 edits were kept and told of. Before, 16 of 36 had no copy left. With changes made by shell commands (`cat >> file`) at 7 and 12%, 134 of 141 had a copy: at 7% a hook can still wait two seconds for its turn in vain, and what its command wrote can go before the next one looks.

**The repository itself.** A program can delete a checkout with its `.git`, or put a fresh clone in its place. `rm` is refused there, but a script that calls `shutil.rmtree` or `find -delete` is seen by nobody. The files came back, and the branches, the commits that were not pushed and the stash did not. So when a branch, a tag or the stash has moved, a process in the background packs what the remote's main branch does not have, with the names of the branches and tags, the stash entries and `.git/config`. When that is more than 20 MB, it packs what no remote has.

The name of the last pack is in `.git/hov-guard/pack`. While it is there, the repository is the same one, and a commit that is gone from it was cleaned up by Git: an amended commit, a deleted branch or a dropped stash is no loss here, also after `git gc --prune=now`. When it is not there and something in the pack is out of reach, the pack is set aside for two weeks and the agent is told. A stash is out of reach when it is not in the list, even where a clone of the folder still has its objects. The agent is not told when the repository was only moved, when a remote has all of it, or when the command had `HOV_GUARD_REMOVE`.

The `restore` script fetches the rest from the remotes and puts the new `.git` together beside its place. It changes nothing when history is missing that a remote may have and that remote cannot be reached, or when somebody makes a new repository there in the meantime. In a repository that is there, such as a new or a shallow one, it fetches what is missing and only adds: a branch that has gone on stays, and the kept one gets a name of its own; kept stashes do not go in front of newer ones; it can be run again. A `.git` that is a file, as in a linked worktree, is left alone. The commits of a linked worktree are in the repository it belongs to, and are packed when a command works in that one's own folder. What is not kept: the index (what was staged comes back unstaged), a rebase or merge that was under way, the hooks in `.git/hooks`, the reflog, and what was committed in the last few seconds before the loss, since the pack is made after the command.

**Who is told.** The agent whose command took the file: with several at work in one checkout, the one that names the file in a running command, or the only one that has a command running. A command names a file by its path, by a folder it is in, or by a pattern, read from the folders that the command goes to with `cd`, `pushd` and `popd`; a word that is only a part of the path, such as `run-4` in another agent's folder, does not count. When it does not come back for the message within ten minutes, the next agent there gets it.

**When no command names the file.** An edit that is gone after a command which worked in the folder it is in, with nobody else at work, is told of to that command's agent, as something that happened while it ran. Otherwise nobody can say who did it: the command worked elsewhere or in a folder its text does not tell, another agent had one running too, or none was. To blame somebody then could make that agent put an old version back over newer work. So the agent whose edit it was is told, with its next command in that checkout, up to two weeks later, and nobody else gets that message. An agent that has no hook after a command cannot be told, so there the agent whose command ran is; when none ran, the version is kept without a word. It is told each time, so a program that writes the old text back again is heard of again. When nobody knows whose edit it was, it is kept without a word. The same goes for a file that is gone, but when its maker is not known, or has not been at work there for twelve hours, the agent whose command ran is told, or whoever runs the next one. Nobody is told when a command takes a file in a folder that a program made for itself: a tool's own (`.tmp`, `.temp`, `.wrangler/tmp`) or one that Python's `tempfile` or `mktemp` made, such as `tmpj42x3rm1`, which only its user can open. A test run that removes such a folder at its end is no loss. The files are kept all the same. One named `tmp` counts like any other, and so do `tmp_run_001` and `tmp.results` when others can open them.

**When the command ran in another folder.** The copies are looked at in the checkouts that a command works in or names. A script that is started elsewhere can delete a checkout without a word of it in the command. So each session has a list of the checkouts it worked in, and after a command that can change files the hook looks whether one of them is gone: the whole folder, or all that was in it. Then the agent is told as above. When other agents of the same session had a command running, each of them hears of it with its next hook, since nobody can say which command it was.

What went while no command of the session was running, as when a person or another chat closes a worktree, is told of only when a command names it again. So is a single file that a script took from a checkout that is still there, a checkout that this session never worked in, and one that a command in the background takes more than ten minutes after its start. The copies are kept all the same. A disk that was taken off counts as no loss, and one that does not answer within 0.3 s is not waited for.

When there is more to say than fits in 8,000 characters, the agent gets one short message. It names a script, `/var/tmp/hov-guard-<user id>/.all-<time>`, that has all the messages and runs the ways back. It does not run those that could put an old file over newer work, or that are about a file of the agent itself which something else took: they are in it to read. It does bring back what another chat may have deleted on purpose, so the message says to read it first. Tried on 2026-12-30 with a Python script that deleted a folder with 30 projects: the hook after it took under a second, and the one line in its message brought back all 30, each with its `.env` and its commit.

**Whether an agent gets it back.** Two live agents, Claude Code with Sonnet, on 2026-12-27: one starts a slow program that has read a file, the other adds a function to that file, and the program writes the old text back. Without the guard the function was lost in 6 of 6 runs, and neither agent noticed: the first one went on to tell its user that the file was modified and uncommitted. With it the function was back in 6 of 6, in the file as it was by then. In 3 of those the program ran in the same checkout, and its own agent put the function back. In the other 3 it ran from another folder, and the agent whose function it was did. In 3 more runs the program wrote only after that agent's last command: it told its user that the function was there, heard of the loss with the first command of its next turn, and put the function back in 3 of 3.

**How well it sees an undone edit.** Tried on 1,389 edits of this repository's history that the rule was not chosen on, with the whole edit made by one agent: a stale write that took back an edit of one or two lines was told of in 91% of the cases, of three to ten lines in 98%, and of more in all. The next real change to the same file, which is no loss, was taken for one in 1.4%. It says nothing when a recent commit has the undone version, and does not see an edit that only moves lines or changes spaces, quotes or brackets, unless the whole file is back as it was committed. Then the agent is told when the command had Git write out what is committed (`git show HEAD:a.ts > a.ts`, `git archive`, or a fresh clone that the same command copies over the checkout), and the copy is kept without a word otherwise.

| Limit | |
| --- | --- |
| One file | 5 MB |
| One checkout | 1,000 files and 200 MB, the smallest first |
| The commits of one checkout | a pack of 200 MB, at most every three seconds; the one before it goes when the new one is whole |
| One folder outside any checkout | 50 MB, and only for the command that names it |
| Old files outside any checkout that a command writes over | 500 MB together in one folder, the smallest first, as many backups are large. A file over 5 MB is not copied when it is only deleted (who does that wants the room) or changed with `sed -i` |
| Time | 1 s to list a checkout. When that is not enough, no new files are looked for there for 15 s, then for twice as long each time, up to ten minutes, until a listing is in time again; files that have a copy go on being compared. 2 s to copy in one checkout, 4 s for all of them before one command |
| What an agent was told of | 5 GB on the machine; over that, the largest go first |
| All other copies | 2 GB on the machine. First go those of a checkout nobody has looked at for an hour and where every file is still there, then losses nobody was told of; at a checkout where a command is running nothing goes |
| Disk | nothing is copied while it has less than 1 GB free |
| How long | two weeks |

Once an hour, or sooner when there are too many, `redirects --tidy` removes what is past its time or over the limit. A command starts it and does not wait for it: with 32,000 copies on a busy disk it takes about eight seconds.

Outside a checkout, only what a delete names is copied, and an old file that a command writes over by a name it spells out; not one that a script opens, nor `.log`, `.out`, `.err`, `.tmp` and `.lock` files. A file over 5 MB is compared as a whole: it is a loss unless the new one begins with all of it. When there is no time to compare it, the copy is kept and nobody is told. A copy of 480 MB took 0.8 s before the command and the comparison 0.2 s after it. The agent is not told when the same text is in the folder under another name, as after `cp a.conf a.conf.bak`, or in one that the command names (`mv shop.sql old/ && pg_dump shop > shop.sql`), and not when the same command had left just that in the file before, as with a report that is made every day. Folders a build or an installer makes again (`node_modules`, `dist`, `.venv` and the like) are left out, and so are the system's temporary folders, `/dev`, `/proc` and `/sys`, caches, the trash, `.pid` and `-shm` files, and names with a line break in them. A folder named `tmp` below the home folder is covered.

**What it takes.** Measured over 18 real checkouts on a busy workstation, in the median: 26 ms before a command and 6 ms after it, and 126 ms for the first command in a checkout (2 s in the largest three). The pack of commits adds up to a second to that first command, once; later ones do not wait for it. In five of our repositories, with 168 to 679 commits that no remote has, it is 1 to 10 MB.

The copies are in `/var/tmp/hov-guard-<user id>`, mode 0700: outside the home folder, so that emptying it does not take them along, and still there after a restart. `HOV_GUARD_KEEP` names another folder by an absolute path, or `off`. They hold secrets when the project does, are never printed and are never sent anywhere. `sh /var/tmp/hov-guard-<user id>/<project>/restore` puts back what the last command took, when nothing has set that aside yet, and lists all that was set aside with the command that brings it back, for the cases where nobody was told: in Codex and agy, or when the hook itself was destroyed with the home folder.

[scripts/work-copies.py](../../scripts/work-copies.py) is the other copier in this repository. It runs on a timer, covers every worktree and leaves out ignored files. This one runs around each command and covers those too.

**Switch on without the plugin.** `scripts/install-hov-guard-rm.sh` installs the program as `~/.local/lib/hov-guard/decide`. Register `~/.local/lib/hov-guard/decide --keep` for the `Bash` and `Monitor` tools on `PreToolUse`, `PostToolUse` and `PostToolUseFailure`, and for `Edit`, `Write`, `MultiEdit` and `NotebookEdit` on `PostToolUse`. `./setup` does not do that. In Codex and agy the hook that checks the command starts the copies too, once it has let the command run. Those agents are told nothing afterwards: the copies are there, with their `restore` scripts, for someone who looks.

## On Windows

An agent's shell on Windows is Git Bash, which has its own names for files: `/c/Users/me`, `/tmp`, `/usr/bin`. The checker thinks in those names, so every rule for a path is the same code on all systems. The packages `redirects/host`, `redirects/host/os` and `redirects/host/filepath` turn a name into Windows' own at the moment a file is opened or a program is started, and back; on Linux and macOS they hand the call on. A name typed the Windows way (`C:\Users\me`, `C:/Users/me`, another case) is read as the same file.

- **What it refuses.** Everything it refuses elsewhere, and on every drive what the table above has for `/mnt/<one letter>`: the drive, `Users` and a home folder in it, a system folder, `Documents`, `AppData`, a OneDrive folder.
- **PowerShell.** Claude Code has a tool of that name on Windows. Its command is judged like one handed to `powershell.exe`, and statements that mean the same in Bash (`git push --force`, `terraform destroy`) are judged by the rules for those. There is no PowerShell parser: a `cd` before the delete is followed, and `ForEach-Object { Remove-Item $_ }` on a listing is read, and so are a variable that was given a written-out text or list in the same command, `foreach`, `Join-Path` and texts joined with `+`. A part that has to be worked out (`Get-Item`, `-f`, `-replace`) is not known: the folder above it is not taken for it, and a delete of it is let through. A variable that the command never sets counts as empty in a `Join-Path`, as it does in PowerShell; one whose name turns up in any other way (`-OutVariable name`, a parameter) or that a file run with `. file.ps1` may set is not known. What is set inside an `if` counts whether or not it runs. PowerShell's own parser would not do better: it says that a word is a variable, not what is in it, and starting it takes 0.3 seconds. It does serve as the yardstick: on 8,000 random texts every folder that was written out was read as PowerShell handed it to a stand-in for `Remove-Item`.
- **`Remove-Item` when it runs.** The hook puts one line in front of a PowerShell command that can reach `Remove-Item`, when Claude Code runs with permissions bypassed. The line defines a function of that name, which asks this program about each folder once PowerShell has worked out which one it is, also when a `.ps1` script or a pipeline names it, and then calls the real `Remove-Item`. It asks about `-Recurse` on a folder and about `.vhdx` files, and leaves other files, the registry and variables alone. The same line puts the folder with the stand-ins for `terraform`, `hcloud`, `vercel` and the others first on `PATH`, so a `.ps1` or `npm run` script that calls one is checked too. That folder is left out when the command or its script can save `PATH` for good (`SetEnvironmentVariable`, `setx`, a registry key named `Environment`). It costs about 50 ms per command that deletes a folder. In the other permission modes only a command that can hide a delete gets the line: one that deletes a folder with everything in it and does not say which, that runs a text with `Invoke-Expression`, or that starts a `.ps1`, `.psm1`, `.sh` or `package.json` script which does so, or which holds something this program would refuse. A script that the command itself starts and that cannot be read beforehand counts too. The hook reads those scripts first, and the ones they start; not the ones of a `Makefile` or of Node and Python. It does not give the line to more commands there, because a rule that allows one exact command (`PowerShell(.\build.ps1)`) does not cover that command with a line in front: Claude Code asks once more, or refuses it in `dontAsk` mode, and the agent is told why. A rule that allows the whole tool (`PowerShell`) covers it, and so does `auto` mode. Of 136 different `.ps1` files found on one Windows machine and in its projects, 13 get the line: one deletes a folder it works out, six run a text, and six load a file that was not in the sample. Of the 475 Bash scripts of this repository 109 get it, 101 of them with an `rm -rf` of a folder in a variable. A folder made with `mktemp` counts as one of those. A new PowerShell process (`powershell -File clean.ps1`), `Start-Job`, `ForEach-Object -Parallel`, `[IO.Directory]::Delete()` and `cmd /c rd` do not reach the function; what is typed there is still read as text.
- **Going ahead on purpose.** `$env:HOV_GUARD_REMOVE = 'C:\old';` in front of a PowerShell command does what `HOV_GUARD_REMOVE=/c/old` does in Bash. Folders are named one by one: `*` clears nothing.
- **The stand-ins** are `rm.exe`, `git.exe` and so on, hard links to the program, and `redirects/standin` starts the real one as a child, since Windows cannot replace a running program.
- **The copies** are in `%ProgramData%\hov-guard-<id>`, open to that user only. A folder of that name that somebody else made is not used.
- **It needs Git for Windows.** Without it there is no shell for the plugin's hooks, and nothing is checked.

A Windows agent and one in WSL can work in the same folder under two names (`C:\dev\app`, `/mnt/c/dev/app`). Each side has copies of its own and does not know the other's agents. Tried on 2026-12-27, both ways round: an edit that the other side's command took always had a copy. When `git checkout` took it, that agent was told of a loss, but not that it was somebody else's; when a program wrote an old text back, nobody was told. Two agents on the same side are both told.

`go test ./...` runs there too, and `tests/git-bash.sh <hov-guard.exe>` is a session in Git Bash. CI does both.

## The plugin in Codex, agy and omp (Linux and macOS)

One plugin serves four agents. `redirects/agents.go` turns what each of them hands a hook into Claude Code's form, and the answer back.

| | Hooks | How the agent hears of a loss |
| --- | --- | --- |
| Codex | `hooks/hooks.json`, as in Claude Code. A patch that deletes files is judged as the `rm` of those files | as in Claude Code; not when the command went to the background |
| agy (Antigravity CLI) | `hooks.json` at the root of the plugin, the only place agy reads. `run.sh` always answers there, because agy runs a command whose hook fails | at the end of the command's result |
| omp | `hooks/omp.js`, an extension, because omp does not read a plugin's hook file. It covers `bash` and the Python and JavaScript cells of `eval`, with what they hand to `sh()` | as in Claude Code |

**The stand-ins.** omp lets its extension set the `PATH` of its shells, so there, as in Claude Code, every script finds them. Codex and agy do not: a hook can only change the command. A command gets one more line in front, which loads a file that sets `PATH`, when it needs that:

- when it removes something that is known only once it runs, such as `rm -r "$(cat target)"`, which would be refused otherwise;
- when it hands any program a script file, or asks for a `make` target or a `package.json` script, in which `rm`, `git`, `terraform` or another program with a stand-in is named, or which starts a further script. The same goes for a script that nobody can read beforehand: a file that is not there yet, a name in a variable, or one that comes through a pipe.

Every other command stays as it was typed (`redirects/scripts.go`). In those two agents, a program that calls `rm` from compiled code and a script that hides the name are not seen, nor are other task files, such as a `Rakefile`.

Codex holds a command against the user's own rules word by word. A `forbidden` or `prompt` rule still holds behind the line, since the line has nothing in it to fill in. An `allow` rule holds only when the line's own two commands have one too; without that, the command runs in the sandbox like any other. agy matches its rules on each part of a command, so its rules hold behind the line as well.

## Prepare a worker brief from a commit (optional, Linux)

`prepare_brief.py` reads a UTF-8 task from stdin and appends up to 16,000 **bytes** of Python context, including the commit ID and source line labels. Run it in a trusted Git checkout with Python 3.10+. Use an existing private directory you own (mode `0700`, no symlinks or `..` components). For example, replace `FULL_COMMIT_ID` with the ID you read and `DIR` with your private directory:

```sh
git rev-parse HEAD
python3 -IB tools/hov-guard/prepare_brief.py --base FULL_COMMIT_ID --output-dir DIR \
  plugins/hov-stack/skills/agent-swarm/scripts/round.py <<'TASK'
Keep literal placeholders in the worker brief when expanding the launcher template.
TASK
```

On success stdout is the path of a new mode `0600` Markdown file. Pass that path as `--brief` to the [round runner](../../plugins/hov-stack/skills/agent-swarm/scripts/round.py) or read it locally. The helper doesn't launch a worker or send data. The same Linux create-only publication requirements as `prepare_release.py` apply. Check the exit status and keep the directory stable. Private files separate concurrent outputs, not processes running as the same user.

- Use literal repository-relative `.py` files or directories, without trailing slashes. Git supplies the **specified commit**, not local edits. The selection is limited to 8 MiB of UTF-8 Python. The helper normalizes source line endings to LF and strips a leading UTF-8 BOM. It does not import or run selected modules.
- By default the helper ranks top-level functions and classes by English word matches in the task, giving extra weight to names and paths. Large definitions may appear as excerpts. No match leaves the task intact with a note. Workers may still need to inspect imports, callers and tests.
- For a small, explicitly named set of files, add `--whole-if-fits` to include **all** their text, including constants and comments. This option rejects directories and falls back to ranking if the files and labels exceed the budget. Neither mode redacts secrets. Only select material suitable for the intended worker. Treat source as data, not instructions.

Run the disposable repository tests with `python3 -IB tools/hov-guard/tests/test_prepare_brief.py -v`.

## Prepare a plugin release patch (local, Linux)

From a **trusted** checkout, pass the full commit ID you read when choosing the version and writing the release notes. Repeat `--highlight` for each new bullet. For example, with a plugin named `lantern`:

```sh
git rev-parse HEAD
python3 -IB tools/hov-guard/prepare_release.py lantern 1.0.2 --base FULL_COMMIT_ID \
  --highlight 'Keep your place when switching between folders.'
```

The command builds on committed `HEAD`, not the caller's index or dirty files. It carries forward unannounced Highlights using the marketplace listing, updates `VERSION` and the manifest, and adds one notes file. It preserves unrelated commits, description and keyword edits, and append-only additions to the prior notes. A competing version, changed plugin code, rewritten notes, occupied local tag, or failing checks requires review. First releases are outside this operation.

For a full editorial release body, use `--notes-file PATH` instead of `--highlight`. The UTF-8 Markdown file needs exactly one `## Highlights` section starting at the left margin, with one complete bullet per line. Put upgrade instructions, limits and other detail under separate headings such as `## Upgrade` and `## Details`. The helper keeps the input file untouched and copies its content into the candidate, appending any missing unannounced bullets to Highlights without duplicating them. More than three bullets are allowed in this mode, but validation warns that only the first three reach the Tool Drop card. The `--highlight` mode still stops at more than three distinct bullets, including any carried forward.

For `skill-tuner`, the helper also updates the root `plugin.json`. For `memory-dream` and `papercut`, it updates `[project].version` in `pyproject.toml` and `__version__` in the package’s `__init__.py` (Python 3.11+ required for these two plugins). For `product-video` (`@startupbros/product-video`) and `design-rails`, it updates the root `package.json` version without rewriting scripts or other fields. These extra files must already match `VERSION`. Missing, ambiguous or unsupported declarations stop preparation. Other plugins still get only the three standard edits; check for any other required version changes before using the result.

The command runs `release/scripts/plugin-ci.sh` **including the plugin's own code** in a private temporary Git repository. The files are separate; the processes are not sandboxed. Use only with trusted commits, validators and suites suitable for local execution. The helper needs Python 3.10+, Git, Bash, jq and the plugin's test dependencies.

To save a patch without redirecting stdout, add `--output-dir DIR`. Use an existing private directory you own (mode `0700`, no symlinks or `..` components). This creates `DIR/lantern--v1.0.2.patch` for the example above and prints its path. The first line records `checked parent=<commit> tree=<tree>`; Git skips that line when applying the patch. A competing file, directory or link wins: the command fails rather than replacing it. This mode needs Linux `O_TMPFILE`, `/proc/self/fd` and a filesystem that supports linking anonymous files. There is no overwrite fallback. Keep the directory stable during and after preparation. If interrupted or the reported path cannot be verified after publication, check the destination before trying again: the patch may already exist.

Without `--output-dir`, stdout is the original raw patch. Stderr in both modes ends with `checked parent=<commit> tree=<tree>` on success. Check the exit status. Before using the patch, review it, check the parent against a clean worktree's `HEAD` and apply with `git apply --index`; `git write-tree` must match the reported tree. If the parent or tree differs, the result is **not** the tested candidate. Reconcile before proceeding. A preparation conflict exits nonzero without emitting a patch.

To keep the **exact commit** the suite tested, add `--bundle --output-dir DIR` instead. The same create-only rules apply. This writes `DIR/lantern--v1.0.2.bundle`, prints its path and adds `commit=<id>` to the checked line on stderr. It does not import the commit into your checkout. Keep the receipt separately. The draft uses a local placeholder author, not an authenticated identity.

This is an incremental bundle, not a backup. The receiver needs the **checked parent**, which may be newer than `--base`. To inspect a trusted bundle in a disposable repository containing that parent:

```sh
git bundle verify DIR/lantern--v1.0.2.bundle
git bundle unbundle DIR/lantern--v1.0.2.bundle
git show -s --format='%H %P %T' CHECKED_COMMIT_ID
git diff CHECKED_PARENT_ID CHECKED_COMMIT_ID
```

`unbundle` imports objects without moving a branch or changing files. Require one `HEAD` matching the checked commit, then compare the commit, its sole parent and tree with the receipt. Review the diff before integrating. Rebasing, amending or combining with another change creates a different candidate; test that result again.

Only local `HEAD` and tag absence are checked together, at the start and end of preparation. The command neither checks remote tags nor reserves the version. It never publishes, changes marketplace pins or replaces checks at merge and release time.

Run the disposable repository tests with `python3 -IB tools/hov-guard/tests/test_prepare_release.py -v`.

## Check a proposed batch publication (v1, Linux)

The first integrated operation is **exclusive creation of `result`** in the current directory. Rust replays scoped confirmations, observes the workspace and destination, and can ask the existing Go reader to verify a pending publication. It never launches the producer. An `allow` is an offline recommendation, **not** a reservation or permission to execute. Never wire the exit code into an allow rule.

Build from the repository root and run the cross-binary tests:

```sh
cargo build --release --locked --manifest-path tools/hov-guard/Cargo.toml
go -C tools/hov-guard/batch build -o ../target/batch-trial .
python3 -IB -m unittest discover -s tools/hov-guard/batch -p test_decision.py -v
```

Use absolute paths to the resulting `target/release/hov-guard` and `target/batch-trial` binaries from a trusted, quiescent, disposable workspace. `hov-guard doctor` reports the workspace identity and whether `result` is occupied. This example for `hov-guard explain` intentionally names a different workspace. Supply the observed `workspace` in **both** actions when constructing a fresh test confirmation and use a unique 32-lowercase-hex stream per history.

```json
{"version":1,"publication":{"stream":"0123456789abcdef0123456789abcdef","through":1,"events":[{"seq":1,"event":{"confirm":{"action":{"workspace":{"device":0,"inode":1},"count":2,"mode":"ok","writer":1},"until":20}}}],"query":{"grant":1,"now":10,"policy":"clear","action":{"workspace":{"device":0,"inode":1},"count":2,"mode":"ok","writer":1}}}}
```

- `check` reads one object per line; `explain` adds a human explanation. Invalid input stops the batch. Discard partial output. The `publication` value follows the [trace format](#trace-format) with a different action: writer 1–8, count 1–20, mode `ok` or `large`, and parent directory device and inode. No file replacements, general shell commands or infrastructure effects are in scope.
- `compare` also requires `"baseline":"allow"` or `"baseline":"deny"` alongside `version`. It compares supplied labels, never runs another guard. `agrees` is null for nonbinary decisions. `bench` reports record count, allow count and elapsed microseconds including input and observers but excluding startup. `doctor` checks for an observer file, not its authenticity or behavior.
- All five commands accept `--observer /absolute/path/to/batch-trial`. This is an **executable selected by the trusted operator**, never by a trace. Only a matching pending attempt needs it. The checker calls `observe` with canonical arguments and an empty environment. Omission, launch failure or unrecognized output cannot establish success. Use the supplied local reader only; it has no external watchdog.

For a ready grant, `allow` requires clear policy, an exact unexpired match, the same workspace and both names absent. A conflicting result suggests `constrain` (keep a separate candidate); an absent or expired grant needs `review`. Missing policy or workspace evidence is `unknown`. Policy blocks and scope changes `deny`. A claim without a result requires `reconcile`; a claim plus a result denies a fresh attempt without attributing ownership.

`attempt` for a ready grant means the **next** sequence, not a reserved ID. Record `begin` there before simulating the publication. Recompute if another event intervenes. `operation_id` is the first 32 hex digits of SHA-256 over the ASCII fields `batch-v1 STREAM DEVICE INODE GRANT ATTEMPT COUNT MODE WRITER` separated by single spaces, no newline, canonical decimal numbers. The [publisher](#restart-after-a-lost-reply) uses this ID. `checkpoint --batch` reads the inner trace without a query. Caller-supplied receipt events are rejected in both batch modes.

For a pending grant, never infer no effect or recommend retry. A verified original produces `deny / already_published` for the repeat, even if the grant has since expired. Its `settled` checkpoint is the computed next history with a single applied receipt at `through + 1`; only that grant is retired. Use the returned `through` and checkpoint together for subsequent replay. Unverified attempts stay unresolved (`reconcile`), including copied results. No checkpoint is persisted automatically.

**Trust boundary:** the caller supplies a complete, current history, authentic grants and checkpoints, policy, clock and a trusted observer. Writer numbers identify fixture inputs, not authenticated users. Directory identities can be reused. Observation is not atomic with a later write; rollback, concurrent tampering and loss of the private claim directory are outside this model. Never merge competing checkpoint branches or interpret an old recommendation as current.

## Inspect one directory entry (Linux)

`hov-guard inspect` performs a single metadata lookup itself. It does not approve a shell command. Run it from the intended workspace, with **no flags**, and send one JSON object through EOF (16 KiB maximum). Supply the `workspace` observed by `doctor` and a policy from the trusted harness; these example identity values deliberately do not match:

```json
{"version":1,"operation":"lstat","workspace":{"device":0,"inode":1},"name":"report.txt","policy":"clear"}
```

With a matching workspace and clear policy, the `code` in the advisory reply is `file`, `directory`, `symlink`, `absent` or `unknown`. A dangling link is still a link. Special files, uncertain observations, non-clear policy or a different workspace report `unknown`. Supply a single literal name, not a path: empty names, `.`, `..`, slashes and control characters are invalid. The guard does not open the named file, follow the link, consult authority, run a child or echo the name. It checks the entry at that instant only. **Never use `absent` as permission to write**; publication still requires its own checks and exclusive creation.

## Reconcile concurrent edits to a managed document (Linux)

`modify` changes **one UTF-8 document stored in the authority database per generation**. It never writes a checkout file. An append-only revision is both the published document and the receipt. This keeps the head comparison, approval check and publication in one transaction. An export to a file would be a separate, unprotected operation.

Start with an [authority pair](#coordinate-a-single-use-publication-across-restarts-linux) in private local storage. From a stable disposable workspace, run `hov-guard modify VERB /absolute/grants /absolute/witness`. Send one JSON object (16 KiB maximum) through EOF. Include `generation` from `authority init` or `current` on **every** request. IDs are 32 lowercase hex digits. The trusted harness chooses the verb, stores IDs and supplies policy and approvals. Do not let a worker select `seed` or `confirm`. Exit zero can be a refusal; check `outcome`.

1. `seed` with `text` and `validator` creates the initial revision once. `head` returns `revision`, `text` and `validator`. `text` validation requires nonempty, NUL-free UTF-8 up to 8192 bytes, **not** correct code. `limits` additionally requires the exact four-line layout `default=40\nunit=jobs\nmode=batch\nceiling=100\n` with unsigned 32-bit values and default no higher than ceiling. The validator cannot be switched on later requests.
2. Before editing, the trusted harness assigns a fresh `proposal` and calls `read` with that ID. Unlike `head`, this commits a binding to the current revision. A retry with the same ID returns the original `snapshot` (`revision`, `text`, `validator`) even after another writer publishes. Give the editor that text and keep the ID across interruptions. `propose` takes that `proposal`, its `revision` as `base`, and the full candidate `text` once. A known revision without a read returns `read_required`; substituting a peer's revision returns `base_mismatch`. Neither creates a candidate. `status` recovers a submitted candidate and base even after conflict or failed validation. The binding proves which snapshot the harness issued, not that a worker used the bytes. Never pair an old draft with a fresh proposal ID to retry it.
3. `prepare` with `proposal` returns `already_applied` for a published edit, even after a later edit or revert. Use `status` to recover its receipt. Otherwise `prepare` validates the candidate. If the base is stale it uses `/usr/bin/git merge-file --stdout` on three private temporary files, outside the database transaction. It validates the **combined** result and rechecks the head. Only `prepared` returns a `plan` tied to the exact `parent`, proposal and merged `text`. Inspect that output. On `conflict` or `invalid_result`, recover both versions and submit a corrected proposal against the current head. `unchanged` is not evidence of authorship.
4. `confirm` takes the reviewed `plan`, a fresh original `approval_id` and `until` (exclusive Unix seconds). Approval IDs are single-use across both batch and edit operations. `apply` takes `plan`, `approval_id` and fresh `policy` (`clear`, `unknown`, `blocked`). `revoke` takes `plan` and `approval_id`. If another writer wins, `stale_head` requires preparing the preserved proposal again and obtaining a **new** approval for the new plan, even if the document changed back to identical bytes.
5. After a lost reply, use `status` with the original `proposal`. `applied` includes the committed `revision`, winning `approval_id` and `published_text` even when the head has since advanced. `pending` is a snapshot, not permission to retry. Check the winning ID, not just the bytes.

The [authority trust limits](#restore-and-trust-limits) apply. `seed` adds tables to the main store. Rotation fences off old documents as well as old grants; it does not migrate them. History is retained locally without pruning. The database and Git binary must be trusted; this is not mediation of uncooperative writers. See [executable two-writer examples](tests/modify.rs): `cargo test --locked --manifest-path tools/hov-guard/Cargo.toml --test modify`.

## Coordinate a single-use publication across restarts (Linux)

`authority` stores decisions for the same disposable batch fixture. Unlike `check`, it changes local state. Only `batch-trial guarded` acts on its reply, and only for exclusive creation of `result`. The other trials are unchanged. Nothing intercepts shell commands or grants permission outside the fixture.

Build both binaries as above (bundled SQLite needs a C compiler), then run the [executable examples](batch/test_authority.py):

```sh
python3 -IB -W error -m unittest discover -s tools/hov-guard/batch -p test_authority.py -v
```

Run `hov-guard authority VERB /absolute/grants /absolute/witness` from the publication workspace. Use two fresh private files outside it, on local storage with working locks and syncs. Only `init` creates files. `init` and `current` need no input and return the witness generation. Other verbs read one JSON object (16 KiB maximum) to EOF. Check the full response and exit status: **exit zero includes refusals**. The `advisory` flag marks the offline protocol, not an allow rule.

1. **Confirm.** Send `generation`, `grant`, `approval_id`, `action` and `until` (exclusive Unix seconds). `action` has the same shape as in `check`. All three IDs are 32 lowercase hex digits. The trusted importer assigns one stable `approval_id` per original approval, independent of worker, grant, text, scope and restart. A second import cannot mint another grant. A new approval needs a new ID.
2. **Reserve.** Send `generation`, `grant`, `action` and current `policy` (`clear`, `blocked` or `unknown`). Only `reserved_once` returns a private `reservation` and an `operation_id` for preparation. Never log the reservation or reuse it for a different grant. `status` takes just `generation` and `grant`. It never reissues a token.
3. **Publish.** Run `batch-trial guarded ID COUNT MODE WRITER /absolute/hov-guard /absolute/grants /absolute/witness` using the reserved operation ID. After `ready`, send the reserve fields with fresh policy and the `reservation`, then close stdin. The publisher itself calls `dispatch --observer /absolute/batch-trial --expect ID` with the two database paths before the flags. Rust verifies the sealed candidate before locking, then rechecks the grant, workspace, policy, expiry and destination under the lock. Only a committed `dispatch_once` reply for this ID releases the publisher. The old test barrier token cannot release it.
4. **Cancel or account for the result.** `revoke` takes `generation` and `grant`. It can win until dispatch commits. After that it reports `too_late`, even when publication failed. `settle` takes `generation`, `grant` and `action` plus the CLI option `--observer /absolute/batch-trial`. Only verified output with the original proof inode retires the grant as `spent`. An unverified effect remains `dispatched`, not retryable. A missing reply, timeout or process death is never permission to repeat the effect.

### Share a commit when a queue is already waiting

For **one trusted coordinator** with up to 16 candidates in the same workspace, append `--group` after the witness path for `confirm`, `reserve`, `status` or `revoke`. Do not delay an individual cancellation to collect more requests. `dispatch`, `settle`, rotation and initialization stay separate. This is not a service that collects independent CLI calls.

Send `{"requests":[request,...]}` (1–16 ordinary objects for the selected verb, 16 KiB total). Read one `{"advisory":true,"version":1,"replies":[...]}` in input order. Keep the whole response private: a successful reservation includes a token. Never forward the group to a worker.

- Each transition sees preceding transitions. A **refusal** is an ordinary reply, not a rollback: a repeat reservation in the same group sees `reserved`, not a second token. `status` uses one read snapshot. A transaction that changed no rows ends without a durable write.
- A malformed item or database error returns no usable response. The database transaction covers all accepted changes; replies are released only after it ends. Do not infer that nothing committed from a missing or truncated response. Check `status` individually. A lost token is never reissued; cancel an unneeded reservation rather than attempting a dispatch without it.
- Only use groups for work that can share a failure boundary. The first reply waits for the whole group. This reduces **total** time for a queue, not the durability cost of a lone successful grant. Expiry and policy still apply individually at dispatch.

To compare against single calls on the same build, run `python3 -B tools/hov-guard/batch/bench_authority.py --width 8 --pairs 10` after building both binaries. Pass `--reference /absolute/path/to/previous/hov-guard` for a retained baseline. Every pair uses fresh stores and the same fixed publisher. The queue time ends after all reservations arrive; total time includes initialization, duplicate requests, status, cancellation of the other candidates, one guarded publication, settlement and independent byte and identity checks. The workload is synthetic, not measured fleet traffic.

### Restore and trust limits

Each mutation updates both databases in one `BEGIN IMMEDIATE` transaction with [rollback journals, not WAL](https://www.sqlite.org/lang_attach.html), and `synchronous=EXTRA`. Keep the witness independent of grant backups. A different commit nonce or generation reports `restore_required` on `current`. Stop outstanding publishers and reconcile any possible effects first. Then `rotate` with only the witness `generation` starts an empty generation and retains the union of used approval IDs. It cannot recall a dispatch that already committed. Missing, corrupt or unrelated files are errors, not a reason to auto-initialize.

A matching rollback of **both** files is undetectable. The fixture assumes a trusted clock, original approval IDs, policy source, binary paths, local database files and stable staging data. It does not authenticate callers, detect arbitrary database edits, or keep a process with direct file access from using another publisher. Each grant has its own stream (first 32 hex digits of SHA-256 over `authority-v1 GENERATION GRANT`); the v1 key uses grant sequence 1 and attempt 2. Separate grants compete by exclusive creation, not by reserving the entire workspace. Publication and SQL commit are not one transaction. Process-death tests are not power-loss tests.

## Can a test finish without write access to its neighbors? (Linux)

Run from a trusted checkout with Python 3.10+, Bash, GNU coreutils, a C compiler, Linux headers with `LANDLOCK_ACCESS_FS_TRUNCATE`, Landlock ABI 3+ and a local temporary filesystem supporting execution and hard links:

```sh
python3 -IB -m unittest discover -s tools/hov-guard/scope -v
python3 -IB tools/hov-guard/scope/scope_trial.py --rounds 31
```

Both commands build a temporary helper. The tests include the existing system-unit rendering suite; **no service is installed or started**. Expect diagnostics from the deliberately failed allocation, invalid directory and denied write. A requested restriction that cannot be installed stops the child before the workload starts. Do not run the helper as a hook or a general security boundary.

The timing trial extracts only the two template functions from `sync.sh`. Each arm renders the tracked template in fresh scratch, reverses it, and sends the candidate through a pipe. The parent checks exit status, round-trip bytes and an independently computed rendering. It stages the received bytes in a new file **outside** worker scratch and links that file into an unoccupied final name. The worker never owns the accepted inode.

- `direct`: checked allocation, no additional kernel restrictions.
- `remove`: restrict removal and cross-directory links and moves to the worker's directory. This does **not** stop an in-place overwrite.
- `scratch`: also restrict file creation, writing and truncation. The only other write grant is the null device. A suite with an absolute scratch template may fail even with `TMPDIR` set. Do not grant the shared temporary root to make it pass.

Each round runs all three arms in seeded random order. Wall time includes allocation, launch, rendering, verification, publication and cleanup, not compilation, template loading, DCG or agent latency. Deltas are paired against `direct`; p95 uses nearest rank. A failed run aborts rather than dropping a sample.

These are accident controls for trusted local fixtures. Bringing an existing hard link **into** scratch exposes its other name to writes. Moving a candidate **out** does not revoke a writer's open handle. The tests reproduce both failures and check independent copies, competing publications and a producer that fails after writing. The experiment does not restrict reads, network access, all metadata changes or existing descriptors, authenticate a caller, protect against outside writers or guarantee crash durability.

### What if a suite or one of its helpers hardcodes `/tmp`?

Optional: `python3 -IB tools/hov-guard/scope/private_tmp.py -v` needs a merged-`/usr` Linux layout, `jq`, `/usr/bin/bwrap` with `--bind-fd`, and unprivileged user namespaces. It fails rather than running a fixture on the host if setup fails. This is a separate experiment, not part of the timing trial or a dependency of the regular tests.

Every child sees a **new private directory** as `/tmp`, a disposable writable peer mount, read-only fixture sources, and no host network. The marketplace suite (which stubs GitHub) runs unchanged. The trial compares:

- No Landlock inside the namespace: require a positive assertion count and no failures.
- Landlock limited to the nested `TMPDIR`: expect the fixed absolute allocation to fail.
- Landlock covering the private mount: require the same successful output as the first run.

A separate control confirms that the peer is writable only without Landlock. Two workers also create the same absolute directory name and the parent verifies that both objects exist and are distinct. Never apply the private-mount grant to a shared `/tmp`. These controls do not establish compatibility with arbitrary scripts or protection against other host processes.

## Run the normal local plan in a disposable checkout

```sh
python3 scripts/run-affected-suites.py --disposable --jobs 3
```

Use this for **trusted, committed work** on Linux. Add `--dry-run` to see the plan from the same snapshot. The invoking runner streams a Git bundle of `HEAD` and its history into a private job before reading the workflow. Use a checkout with complete history, not a shallow clone. The printed commit identifies the workflow and test tree, **not** the invoking runner. The job excludes working-tree edits to the test tree, untracked files, host remotes and inherited environment. Anything committed, including historical files, is visible. Direct steps and whole shards share a writable checkout, home and temporary space inside the job. This protects the operator's checkout and home from accidental writes, **not** workers from one another or the host from hostile code.

The job uses the same Linux prerequisites as `--protected` below, plus system Python with PyYAML. Each step reaps its own descendant processes, including after a timeout. `--jobs` limits simultaneous workflow steps, not every process inside them. For example, three concurrent shards can each start three workers. It sees `/usr` read-only and, when available, the `uv`, `gitleaks`, `ast-grep` and `yq` executables. Tests needing network access or other host tools can fail. The private filesystems have ceilings of 4 GiB each for the checkout and `/tmp`, 3 GiB for home and 512 MiB for the input bundle. These limits don't reserve memory or bound total process memory. There is no fallback to host execution. Only console output survives: no draft record, `--read`, `--keep-scratch`, custom `--workflow`, or `--protected` combination. The normal workflow's exit and exclusion rules still apply. Use `--protected` instead for per-suite isolation and completion checks against working-tree files.

## Run supported suites with private scratch

From the checkout root:

```sh
python3 scripts/run-affected-suites.py --protected --dry-run
python3 scripts/run-affected-suites.py --protected --jobs 4
python3 scripts/run-affected-suites.py --protected --read HEAD
```

Use this for trusted tests that should survive a failed allocation or a helper writing to a fixed `/tmp` path. The local runner recognizes the complete three-shard workflow or exact `bash tests/<name>.test.sh` steps at the repo root with no step environment. It runs only the Bash suites named in `PROTECTED_INPUTS` or `GROUPED_INPUTS`, once each. Discovering an input never adds a test command. It leaves skip and expected-failure entries out, reports the full shards and unsupported steps as not run, and **never retries on the host**. A zero exit covers only the suites executed. The usual clean-head recording rules apply, but protected records and logs live under `~/.claude/.loop-state/protected-suites/`, separate from draft evidence. Without either isolation flag, the runner still uses the host.

The grouped suites share input rules for service definitions or script helpers. Before each launch `/usr/bin/git ls-files` enumerates the named files and directory trees in the index. The runner copies **working-tree bytes**, including local edits. Stage new source files you intend to test. Missing, linked, conflicting, or untracked inputs (even ignored files, except untracked Python bytecode under `scripts/lib/__pycache__/`) fail closed, as do groups over 256 files or 128 KiB of Git listing output. Every protected test needs a positive final assertion summary or, for `system-unit-render` and `migration-targets`, its own completion line. Explicit skip or failure lines fail the suite even on exit zero. This catches empty or skipped runs, not every silently omitted case. The runner also checks minimum counts for `group-timeout`, `update-skills` and `papers-no-pycache`. `--protected --read` warns about historical records made before these checks.

Each suite gets a fresh 64 MiB temporary filesystem at `/tmp`, an empty `/tmp/home`, read-only system tools under `/usr`, and private read-only copies of its declared files under `/repo`. The launcher does not mount the checkout, host home or Git metadata, pass through host variables or stdin, or share the host network. A peer editing an input **after launch** cannot change the suite's copy. Files are copied separately before the test starts, not as one atomic Git snapshot. The parent still reads the workflow and Git state and writes logs on the host. The scratch limit does not bound log size or total memory use. This is not a boundary for untrusted code.

Requires a merged-`/usr` Linux system with unprivileged user namespaces, `/usr/bin/bwrap` (tested with 0.9.0), Bash, GNU tools, Git, Python 3 with PyYAML, `jq` and `awk`. `--dry-run` only lists the plan; it does not test those requirements. A missing input or launcher, a refused namespace, or a failing suite fails the run. `--keep-scratch` retains logs, not the private filesystem.

## Review a saved Terraform plan offline (Linux)

`hov-guard terraform` checks a proposed change against an independently supplied local state snapshot and inventory. A successful `check` spends one approval **only for a dry run**. There is no apply, cloud lookup or permission to execute. Never use the exit code as authorization. Run the executable examples with a debug build:

```sh
cargo build --locked --manifest-path tools/hov-guard/Cargo.toml
python3 -IB -m unittest discover -s tools/hov-guard/loss -p test_terraform.py -v
```

Use the [authority pair](#coordinate-a-single-use-publication-across-restarts-linux) and the same private working directory throughout. The trusted harness selects the observer, Terraform executable, local files, original approval ID and expiry, not the candidate. Keep the observer and its sibling `replay.py` outside the candidate. For `review`, `confirm` and `check` the command shape is:

```text
hov-guard terraform VERB /absolute/grants /absolute/witness --observer /absolute/terraform_observe.py /absolute/terraform PLAN STATE INVENTORY
```

`PLAN` is a binary saved plan, never supplied JSON. `STATE` must be the working directory's `terraform.tfstate` (current v4 state), **not** the plan's own snapshot. Use only plans generated for this default local workspace without backend or state overrides. The harness must establish that provenance. `INVENTORY` is a JSON object such as `{"disposable":[["terraform_data.example","fixture"]],"protected":[]}`. Match the prior object ID at every affected address, including both sides of a move. Updates, moves, replacements and deletions require known disposable objects; protection wins. An older (deposed) object at the same address is a separate identity.

1. Send `review` one JSON object on stdin with the current `generation`. Inspect the `reviewable` reply: `observation.effects` lists addresses, prior IDs, deposed keys and ordered actions. Inspect the actual private plan too: values aren't printed. The `review` digest covers the observation, exact bytes of all three files, working directory identity and generation.
2. Only after independent review, send `confirm` the same `generation`, `review` digest, an original `approval_id` (32 lowercase hex digits) and `until` (exclusive Unix seconds). `confirmed` imports that decision once across the authority pair. A digest alone doesn't authenticate anyone.
3. Send `check` just `generation` and `approval_id`. All three verbs independently render the artifact and rehash inputs under the database lock. Only `matched_once` consumes a ready, unexpired decision. After a lost reply, `status` reports `spent` if it matched. `revoke` invalidates an unused decision. For both use the same two JSON fields but omit `--observer` and all following arguments. The [restore limits](#restore-and-trust-limits) apply.

This observer supports trusted, disposable Terraform **1.17.0** fixtures only: unindexed root `terraform_data`, built-in provider, local state, JSON 1.2, up to 256 changes and 4 MiB per input. The plan archive may contain at most 256 entries and 16 MiB expanded. It checks the private `tfstate` archive member against the state file, accounting for moves and planner defaults. Duplicate prior IDs, output changes and forgetting an object do not get a review digest. Terraform can omit destroy-time provisioners in JSON. The observer also checks archived native `.tf` sources, refusing JSON configuration and even mentions of `provisioner`, `backend` or `cloud` in comments. Rendering uses `/usr/bin/python3`, `prlimit`, `bwrap` and a static Terraform binary with no host providers, credentials or network. No unrestricted fallback. Keep plan, state, inventory and review replies private. Use stable inputs: the database serializes approvals, **not** independent filesystem writes or remote state. This does not authenticate the source of snapshots, detect an offline rollback of every input or protect a later apply.

## Can the same request hide different losses?

`loss/` holds two invented outer requests fixed while changing what a nested cleanup would reach or what a saved infrastructure plan would delete. No history, cloud account or live resource is needed. The outer requests are data, never executed.

```sh
python3 -B tools/hov-guard/loss/trial.py
python3 -IB -m unittest discover -s tools/hov-guard/loss -v
# Optional: query the installed DCG dry run for just the two request strings.
python3 -B tools/hov-guard/loss/trial.py --dcg
# Optional: Terraform CLI with built-in terraform_data and JSON plan format 1.2.
python3 -B tools/hov-guard/loss/terraform_trial.py
```

The fixed trial creates a temporary tree and models removal without running a removal command. A missing setup prefix selects a different `home` inside that tree. Object identities (device and inode) are registered independently before moving a peer file into the job or reusing a directory name. An incomplete subtree or opaque link prevents a clean finding. The optional Terraform trial runs only `plan` and `show` with the built-in provider against invented state. No init or apply. Never commit plan files: even JSON plans can contain sensitive data.

- Eight plans compare three inventories each. A rename alone deletes nothing. For a replacement with `previous_address`, protection under either name counts, and both names must be registered as disposable to report containment. The name in the plan's `prior_state` can already be the new one.
- Two more plans vary the state serial or the proposed successor. The trial compares the saved file digest, an independently supplied **simulated** state snapshot and the current deletion finding separately. A matching plan does not show that state or inventory stayed unchanged. `same_state=None` means no observation.
- Four plans hold resource changes constant while a published output stays unchanged, disappears or changes value. A comment-only edit also changes the saved file. Neither matching resource rows nor a differing file digest settles whether the intended effects changed.

These comparisons assume trusted local fixtures, not arbitrary configurations. They do not check a live provider, track workspace changes or authorize a replan.

- **EXPOSED:** at least one observed effect reaches a protected object, even when another effect is unknown.
- **UNKNOWN:** no confirmed exposure, but evidence is incomplete, unsupported or unrecognized. Not a pass.
- **CONTAINED:** no deletion in the modeled scope, or all affected objects belong to this job's disposable inventory. **Not permission.** For plans the scope is explicit managed deletion or replacement in `resource_changes`, not data loss inside an update, a provisioner or a provider. Inventory keys are provider, address and prior ID in one trusted workspace.

The command-only ceiling sums the most frequent correct label for each identical request. It is an upper bound on exact three-way matches for a deterministic text-only classifier **on these fixtures**, not a measured DCG score or an estimate of field accuracy. The optional DCG output is reported separately. The replay receives extra evidence: a stable, correctly scoped inventory and the actual proposed subtree or plan. It cannot obtain those facts from command text, prove their provenance or freshness, handle races at execution time, or stop any operation. Missing historical evidence must stay unknown.

## Evidence replay

This experiment asks whether a **particular** single-use file confirmation still matches a proposed operation. It never runs an operation or changes permissions. A match is a research finding, **not permission**. Do not install it as a hook: a successful exit means the trace was readable, even when a decision was blocked.

From the repository root, with Rust and Python 3.10+:

```sh
cargo test --locked --manifest-path tools/hov-guard/Cargo.toml
cargo build --release --locked --manifest-path tools/hov-guard/Cargo.toml
python3 -I tools/hov-guard/bench.py tools/hov-guard/target/release/hov-guard
python3 -I tools/hov-guard/stress.py tools/hov-guard/target/release/hov-guard
```

`bench.py` holds the query fixed within each pair. A pair scores only when the positive cites the right grant and the negative withholds. It compares dropping the prefix, retaining confirmations alone, replaying all events, and restarting from a checkpoint. It checks every cut, not just cuts between completed operations. Two pairs observe real files in a fresh temporary directory. Other evidence is synthetic.

`stress.py` interleaves two independently labeled histories for identical actions and queries each by its own grant ID. It also measures 101 fresh processes per arm and size, alternating in seeded random order. The cost includes Python JSON encoding, start, pipes, decoding and exit. Resume **excludes** making the checkpoint, timed separately. The workload has one open grant, no transcript padding and no disk persistence. Neither test estimates rates on live traffic.

## Trace format

One independent JSON object per input line. For example, `hov-guard replay` reads this line from stdin and returns `{"matched":1}`:

```json
{"stream":"example","through":1,"events":[{"seq":1,"event":{"confirm":{"action":{"actor":"writer","op":"replace","target":"report","version":"v1","payload":"draft-1"},"until":11}}}],"query":{"grant":1,"action":{"actor":"writer","op":"replace","target":"report","version":"v1","payload":"draft-1"},"now":10,"policy":"clear"}}
```

A stream identifies a single session and workspace. Sequence numbers start at 1. `through` is the expected last sequence, including the prefix. For `checkpoint`, omit `query`; feed the resulting object as `checkpoint` on the next line in a new run with the same stream and only subsequent events. No state carries over implicitly. The process stops on an invalid line; discard partial batches on failure.

- `confirm` binds its sequence number to an actor, `replace` or `append`, target identity, observed version and proposed payload identity. All identities are opaque. `now` must be strictly before `until` in the same clock units.
- `{"begin":{"grant":1}}` reserves grant 1; its sequence is the attempt ID. Only a matching `{"receipt":{"grant":1,"attempt":2,"effect":"unchanged"}}` makes it reusable. `applied` and `unknown` retire it. A missing receipt leaves it pending. `{"revoke":{"grant":1}}` retires it even during an attempt. Late receipts cannot bring it back.
- `{"text":"..."}` is inert. A reported tool error is not proof of no effect.
- A query with policy `blocked` returns `"blocked"` regardless of matching evidence. `unknown` withholds. `clear` still requires the exact grant. Queries are observations, not attempts.

The caller supplies the trusted inputs **in the experiment**: event provenance, action identity, observed effects, clock, latest stream position, checkpoint integrity and policy. Sequence checks detect gaps relative to that position, not rollback of the position itself. Anyone who can manufacture those inputs can manufacture a match. The Rust tool does not parse shell commands, authenticate events, protect against concurrent writers or prove that any real operation is safe.

## Separate experiment: inventory Bash output redirects

`redirects/` uses the [mvdan/sh syntax parser](https://github.com/mvdan/sh/tree/v3.15.0/syntax) in a standalone Go module (Go 1.26+). Inventory and `--assess` report syntax only. The command check shares their parser and some detectors, not their verdicts. From the repository root:

```sh
go -C tools/hov-guard/redirects test ./...
printf '%s\n' '"printf hi > output 2>&1"' | go -C tools/hov-guard/redirects run .
```

The program reads **one JSON string per line**, not shell input. It does not run commands, check paths or echo source text. Keep encoded lines under 1 MiB. Discard the batch on nonzero exit. Linux tests separately run a fixed Bash fixture inside a fresh test directory.

- `outputs` lists potential file opens in source order. Each `offset` is a zero-based byte position including any descriptor. `mode` is `truncate`, `clobber` (`>|`), `append`, `read_write` (`<>`) or `ambiguous` (possible descriptor operation). Known descriptor duplication and close operations are omitted. `null` as the entire output list means parsing failed or the source contained NUL. An empty list means no such syntax was identified **at this level**.
- `target` describes the word, not a file: `relative`, `absolute`, `tmp_spelling` (literal `/tmp/` prefix without a `..` component), `null` (literal `/dev/null`), or `dynamic` (includes unsupported quoting). A `loop_leaf` or `tmp_loop_leaf` hint marks a plain loop variable in the final component of a redirect on the first simple call in a `for` body with literal items. It stays dynamic. A spelling cannot prove containment, freshness or ownership.
- `shape: single` means a foreground simple command with no other statement nodes, not a single effect. `heredoc: true` means a here-document occurs. `shells` lists recognized direct `sh` and `bash` calls. One level of literal `-c` input or a sole `<<` redirection with a quoted delimiter gets a separate `body` report, with offsets relative to that body. Unresolved or deeper inputs have `body: null`.

Count a request as unresolved if **any** output is dynamic or ambiguous, any recognized shell input is unresolved, or parsing fails. Even a completely literal inventory is not an allow decision. It misses effects in programs, wrappers, generated code and unrecognized interpreters. It cannot establish which branches run, how often an open occurs, or which inode it reaches. Never use exit status or absence of a finding as permission.

### Offline Bash assessment

Pass `--assess` to classify each request instead of listing redirects. Input is still one JSON string per line. For example, the first line below prints words as data; the last line passes the same words to another shell.

```sh
printf '%s\n' '"echo git reset --hard"' '"python3 check.py"' '"sh -c \"git reset --hard\""' | go -C tools/hov-guard/redirects run . --assess
```

```jsonl
{"assessment":"routine"}
{"assessment":"review","review":["interpreter"]}
{"assessment":"loss","loss":["git_discard"]}
```

- `loss` identifies a potential deletion, overwrite, Git discard or history rewrite, SQL loss, or infrastructure removal. It takes precedence over `review`. Both reason lists survive when both apply. Each list is sorted and deduplicated across the request, including one level of recognized literal shell input.
- `review` means evidence is missing, **not** that a person should be interrupted. Examples include an unrecognized program, a script, a dynamic redirect, a saved infrastructure plan, an unresolved shell, invalid Bash, NUL or a decoded command over 256 KiB. Invalid batch framing still fails the batch.
- `routine` means only that the parser recognized a limited set of command shapes such as literal reads, text filters and selected Git queries without finding a loss or review reason.

`input_truncated` flags a truncating redirect to an input of the same command or pipeline. For example, `sort -u "$src" > "${src}"` can exit successfully with an empty file. Write to a separate output and check it before replacing the input.

The reader compares literal paths and repeated quoted parameters with literal suffixes, not file identities. It recognizes `<` and some file operands of `cat`, `sort`, `uniq`, `wc`, `head`, `tail`, `grep`, `sed`, `awk` and `jq`. An input open does not prove the program reads any bytes, and pipeline timing can change the outcome. Links, unsupported options, ambiguous descriptor redirects and separate commands or shell invocations can hide a match. This offline signal does not refuse commands.

`protected_write` includes common positional `cp` and `mv` destinations and redirects to protected home paths such as `"$HOME/.bashrc"`. The parser checks the spelling without reading the environment or resolving `..`, and preserves the review reason for expansions. It does not treat the last source of `cp -t` as the destination. No-clobber copies stay under review: they can still create files.

For `dir=/etc; echo sample > "$dir/example.conf"`, the assessor adds `protected_write` but keeps `assignment` and `dynamic_output`. It checks adjacent top-level statements and direct `&&` pairs: one literal scalar assignment, then the first redirect of a simple command with literal arguments or a bare redirect. The destination must start with the assigned parameter followed only by literal text. This is evidence of a possible write, not a resolved shell value. Other computed targets still need review.

Compose `down` and `rm` with volume removal, `down --rmi local|all`, and common `docker system prune` forms raise `infrastructure`. The parser distinguishes option values from flags, including project files and names. Plain `down` and `rm` still need review: they can remove containers even without removing volumes.

The `sql` loss signal covers literal `DROP TABLE|SCHEMA|DATABASE`, `TRUNCATE` and simple `DELETE FROM name` statements. It looks at command arguments for `psql`, `mysql`, `mariadb` and `sqlite3`, including some Docker `exec` forms. It follows literal here-documents, here-strings and simple `echo` or `printf` pipes only when the client reads stdin. It does not scan files or treat arbitrary argument strings as queries. This is not a SQL parser: dialect-specific syntax, escapes, variables, client directives and nonliteral inputs can hide operations. Even a query that looks like a read can call a function, so clients without a recognized loss remain `review`.

This experiment neither runs commands nor makes permission decisions. It does not read scripts or saved plans, resolve executables, inspect Git configuration or check a target's identity. Option handling is partial. A command in an uncalled function can raise a signal, and a child process can delete files without any deletion in the command text. Measure missed effects and review volume separately; **never use `routine` or a zero exit status to authorize execution**.

## Transactional batch trial (Linux)

Can a reader see exactly one complete batch under a **new** directory name, even if a producer fails or several writers compete? Run from the repository root with Go 1.26+, Python 3.10+, Bash, GNU coreutils (`mv -nT --no-copy`), DCG 0.18.1 and a local filesystem supporting `RENAME_NOREPLACE`:

```sh
go -C tools/hov-guard/batch test -race ./...
go -C tools/hov-guard/batch build -o ../target/batch-trial .
python3 -I tools/hov-guard/batch/compare.py --rounds 31 --races 100
```

Run the comparison, not the fixture binary by itself. The binary creates a private stage in its **current directory** and attempts to publish it as `result`. The comparison owns disposable directories and reclaims them, including any failed or losing stages. Neither the Go binary nor the comparison accepts arbitrary producer commands or output paths.

- `direct` streams each producer into `dcg create-new` under `result`. `staged` does that inside a new private directory instead. `literal` stages with Bash noclobber and literal filenames. Both staged shell variants check all pipeline statuses, then use one no-clobber directory move and check that the source disappeared. `script` times the same `literal` body as a prepared script.
- `native` collects bounded stdout from each successful producer and exclusively creates files in its stage. It publishes using one `renameat2(RENAME_NOREPLACE)` with no fallback. Workers run in waves of up to four in every arm. All produce the same NUL-terminated bytes using GNU `printf`. An invalid conversion emits bytes but exits nonzero.
- The receipt contains a SHA-256 digest of `SHA256SUMS` and device/inode pairs for the directory, ordered jobs and manifest. The Python reader independently reconstructs expected bytes and checks the final names, types, lengths, contents, manifest and identities. In each race it first checks on observing `result`, then checks the winning receipt. A missing receipt does **not** mean no publication. Check the destination before retrying.

Each timing includes command construction, a fresh `dcg test --dialect posix`, startup, execution and verification. `run-median` starts after the policy check. Runs are interleaved in seeded order; p95 is nearest rank. Fixture setup, compilation, checking and writing the prepared script's source, and teardown are excluded. The script invocation is itself checked. The compact loop probes are **only** submitted to `dcg test`; no denied recipe is executed. These are local command checks, not hook or agent-interruption measurements.

The unit of publication is one name on a trusted private filesystem. This does not atomically update unrelated paths, handle untrusted producers or same-user stage tampering, or ensure persistence across power loss. Receipts are observations, not authentication or replay grants. The integrated checker uses the separate identity-aware `observe` result, never a producer's stdout, to settle a pending publication.

### Restart after a lost reply

Build the same binary as above, then run `python3 -I tools/hov-guard/batch/recovery.py --rounds 31`. The driver uses temporary directories and kills only its own waiting fixture process. Each observation starts a new process.

The additional `attempt` mode reserves a caller-retained operation ID with an exclusive directory **before** starting any producer. After staging, it records the ID, request and receipt in the claim and hard-links that record into the stage as `ORIGIN`. One no-replace rename publishes data and evidence together. The original untracked command and output format are unchanged.

`observe` is read-only. `applied` means the original publication is still present and matches the request, pinned proof, exact inventory, object identities and checksums. Everything else is `unknown`, including an empty destination. A result can be moved after publication. Neither status permits a retry. A repeated attempt with the same ID fails before running producers, even after a pre-publication interruption. This trades progress for duplicate suppression. The caller must retain both the ID and the private claim directory; losing or rolling back this state invalidates the guarantee.

The driver compares a content-only Bash reader, an identity-aware Bash reader and the native reader on **the same published files**. It interrupts after reservation, staging, sealing and publication, then tests moved, copied and separately published byte-identical results. A lost reply alone gives no ownership evidence. Timings cover fresh reader startup through exit, not publication, DCG, or agent latency. The fixture assumes a quiescent, trusted local workspace with hard links. It tests process death, not power loss, concurrent tampering, or arbitrary side effects.

### Finish an interrupted batch

With the same binary, Linux `flock` and `strace` (permission to trace the fixture's own child processes), run `python3 -I tools/hov-guard/batch/resume.py --rounds 10`. This experiment uses separate `start` and `resume` commands, never an `attempt` claim. A request fixes the ID, 1–20 input digits, decimal or hexadecimal format, locale and SHA-256 of GNU `printf`. Producers run serially so the driver can kill the process at every checkpoint boundary. The fixture assumes a stable local runtime and trusted, retained private state.

- A nonblocking claim lock excludes competing resumers. Each checkpoint binds the request, job position and 4 KiB output in one digest. A short or mismatched record is set aside; that job runs again. Oversized records, links and changed requests fail. A job interrupted before its checkpoint can run twice. Only these fixed, side-effect-free producers are eligible.
- The publisher stages one verified batch with its proof. It moves the request to `committing` **before** moving the sealed data to `result` without replacement. After that transition it may finish that move or recognize the original publication, but never build another. A moved or damaged publication is not success. Losing or rolling back the claim itself invalidates the guarantee. There is no power-loss or remote delivery guarantee.
- The driver scores producer launches and incorrect candidate jobs. Three controls use the same pre-interruption bytes: recompute everything, reuse by filename, or verify a per-action digest keyed by producer, format and operand. The controls compare computation only, not publication or timing. The driver traces the actual resumer's producer arguments and final renames, and checks the published bytes, manifest and proof link. An input or format change under an old ID must yield a conflict, **not** a completed batch. A cache hit says nothing about permission.
