package main

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// A mirror deletes from its destination everything the source does not hold.
func TestDecideRsync(t *testing.T) {
	l := newLab(t)
	for _, dir := range []string{"/empty", "/copy/repo-a", "/new"} {
		if err := os.MkdirAll(l.root+dir, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Symlink(l.home, l.root+"/way-home"); err != nil {
		t.Fatal(err)
	}
	for name, patterns := range map[string]string{"/skip-git": "node_modules\n/.git/\n", "/skip-build": ".github\ndist\n"} {
		if err := os.WriteFile(l.root+name, []byte(patterns), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	l.check(t, []decideCase{
		{"into home", "", "rsync -a --delete {root}/empty/ ~/", keep.Home, "{home}", "fixed"},
		{"into home, the short spelling", "", `rsync -a --del {root}/empty/ "$HOME"`, keep.Home, "{home}", "fixed"},
		{"into home, options last", "", "rsync {root}/empty/ ~/ -a --delete-after --exclude .cache", keep.Home, "{home}", "fixed"},
		{"into home through a link", "", "rsync -a --delete {root}/empty/ {root}/way-home/", keep.Home, "{home}", "fixed"},
		{"into home from another machine", "", "rsync -az --delete -e 'ssh -p 22' host:/srv/home/ ~/", keep.Home, "{home}", "fixed"},
		{"into home from a folder in a variable", "", `rsync -a --delete "$SRC/" ~/`, keep.Home, "{home}", "fixed"},
		{"into the folder it runs in", "{home}", "rsync -a --delete {root}/empty/ .", keep.Home, "{home}", "fixed"},
		{"into home, the shell for the far side last", "", "rsync --delete host:/srv/home/ ~/ -aze ssh", keep.Home, "{home}", "fixed"},
		{"into the root", "", "sudo rsync -a --delete {root}/empty/ /", keep.System, "/", "fixed"},
		{"into a folder of checkouts", "", "rsync -a --delete {root}/empty/ ~/SITES/", keep.Checkouts, "{home}/SITES", "override"},
		{"into a folder of checkouts, on purpose", "", "HOV_GUARD_REMOVE={home}/SITES rsync -a --delete {root}/empty/ ~/SITES/", "", "", ""},
		{"over a checkout, its history with it", "", "rsync -a --delete {root}/empty/ {repo}/", keep.Checkout, "{repo}", "override"},
		{"over a checkout, only its workflows left out", "", "rsync -a --delete --exclude .github {root}/empty/ {repo}/", keep.Checkout, "{repo}", "override"},
		{"over a checkout, what is left out deleted too", "", "rsync -a --delete-excluded --exclude /.git {root}/empty/ {repo}/", keep.Checkout, "{repo}", "override"},
		{"over a checkout, with a list that does not name its history", "", "rsync -a --delete --exclude-from={root}/skip-build {root}/empty/ {repo}/", keep.Checkout, "{repo}", "override"},
		{"over a checkout, by its path from a mark on", "", "rsync -aR --delete {root}/copy/./repo-a {home}/SITES/", keep.Checkout, "{repo}", "override"},
		{"the folder it runs in into home, by its whole path", "{root}/empty", "rsync -aR --delete ./ ~/", keep.Home, "{home}", "fixed"},
		{"into home from a server, by its path there", "", "rsync -aR --delete rsync://host.example/mod/ ~/", keep.Home, "{home}", "fixed"},
		{"into home from a server, the short spelling", "", "rsync -aR --delete host.example::mod/ ~/", keep.Home, "{home}", "fixed"},
		{"into home from a server, no slash after the module", "", "rsync -a --delete host.example::mod ~/", keep.Home, "{home}", "fixed"},
		{"into the root, by a path in the account over there", "", "sudo rsync -aR --delete host:~/ /", keep.System, "/", "fixed"},
		{"over a checkout from a folder on a server", "", "rsync -aR --delete host.example::mod/repo-a/ {home}/SITES/", keep.Checkout, "{repo}", "override"},
		{"into home, by a path in a variable", "", `rsync -aR --delete "$SRC/" ~/`, keep.Home, "{home}", "fixed"},
		{"into home, the whole path switched off again", "", "rsync -aR --no-R --delete {root}/empty/ ~/", keep.Home, "{home}", "fixed"},
		{"over a checkout, its history only hidden", "", "rsync -a --delete --filter='H /.git' {root}/empty/ {repo}/", keep.Checkout, "{repo}", "override"},
		{"over a checkout, its history named to be copied", "", "rsync -a --delete -f '+ /.git' {root}/empty/ {repo}/", keep.Checkout, "{repo}", "override"},
		{"one checkout into a folder of them, only a history at the top left out", "", "rsync -a --delete --exclude /.git {root}/copy/repo-a ~/SITES/", keep.Checkout, "{repo}", "override"},
		{"each folder into a folder of checkouts", "{root}", "rsync -a --delete copy/* ~/SITES/", keep.Checkout, "{repo}", "override"},
		{"each folder into a folder of checkouts, by its path from a mark on", "{root}", "rsync -aR --delete copy/./* ~/SITES/", keep.Checkout, "{repo}", "override"},
		{"over the keys", "", "rsync -a --delete {root}/empty/ ~/.ssh/", keep.Account, "{home}/.ssh", "override"},

		{"over a checkout, its history left out", "", "rsync -a --delete --exclude /.git {root}/empty/ {repo}/", "", "", ""},
		{"over a checkout, its history left out in one word", "", "rsync -a --delete --exclude='.git*' {root}/empty/ {repo}/", "", "", ""},
		{"over a checkout, its history left out by a rule", "", "rsync -a --delete -f '- .git/' {root}/empty/ {repo}/", "", "", ""},
		{"over a checkout, as version control is left out", "", "rsync -a --delete --cvs-exclude {root}/empty/ {repo}/", "", "", ""},
		{"over a checkout, with a list that names its history", "{root}", "rsync -a --delete --exclude-from skip-git empty/ {repo}/", "", "", ""},
		{"one folder into home, by its whole path", "{root}", "rsync -aR --delete empty/ ~/", "", "", ""},
		{"one folder into home, by its path from a mark on", "", "rsync -a --relative --delete {root}/./empty/ ~/", "", "", ""},
		{"one folder on a server into home, by its path there", "", "rsync -aR --delete rsync://host.example/mod/build/ ~/", "", "", ""},
		{"one folder in a variable into home, by its path from a mark on", "", `rsync -aR --delete "$SRC"/./empty/ ~/`, "", "", ""},
		{"one checkout into a folder of them, its history left out", "", "rsync -a --delete --exclude .git {root}/copy/repo-a ~/SITES/", "", "", ""},
		{"each folder into home", "{root}", "rsync -a --delete copy/* ~/", "", "", ""},
		{"over a checkout, its history protected", "", "rsync -a --delete-excluded --filter='P /.git' --exclude=node_modules {root}/empty/ {repo}/", "", "", ""},
		{"over a checkout, with a list that is not there", "", "rsync -a --delete --exclude-from=skip.txt {root}/empty/ {repo}/", "", "", ""},
		{"a folder of checkouts from another one", "", "rsync -a --delete {home}/SITES/ {home}/SITES/", "", "", ""},
		{"one folder into home", "", "rsync -a --delete {root}/empty ~/", "", "", ""},
		{"one checkout into a folder of them", "", "rsync -a --delete {root}/copy/repo-a ~/SITES/", keep.Checkout, "{repo}", "override"},
		{"into a plain folder", "", "rsync -a --delete {root}/empty/ {home}/build/", "", "", ""},
		{"into a folder of a checkout", "{repo}", "rsync -a --delete {root}/empty/ src/", "", "", ""},
		{"into scratch", "", "rsync -aL --delete --exclude node_modules a b c {root}/tmp/job/", "", "", ""},
		{"into a folder not made yet", "", "rsync -a --delete {root}/empty/ {home}/fresh/", "", "", ""},
		{"onto another machine", "", "rsync -a --delete {root}/empty/ host:/home/user/", ruleCloud, "", "override"},
		{"onto another machine, as a user", "", "rsync -a --delete {root}/empty/ user@host:~/", ruleCloud, "", "override"},
		{"onto an rsync server", "", "rsync -a --delete {root}/empty/ rsync://host/home/", ruleCloud, "", "override"},
		{"tried out", "", "rsync -an --delete {root}/empty/ ~/", "", "", ""},
		{"tried out, spelled out", "", "rsync -a --delete --dry-run {root}/empty/ ~/", "", "", ""},
		{"with no delete", "", "rsync -a {root}/empty/ ~/", "", "", ""},
		{"into a folder in a variable", "", `rsync -a --delete {root}/empty/ "$DEST/"`, "", "", ""},
		{"only listed", "", "rsync --delete ~/", "", "", ""},
	})
}

func TestDecideRimraf(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"home", "", "rimraf ~", keep.Home, "{home}", "fixed"},
		{"home through npx", "", "npx rimraf ~", keep.Home, "{home}", "fixed"},
		{"home through npx, a version named", "", "npx --yes rimraf@6 --glob \"$HOME\"", keep.Home, "{home}", "fixed"},
		{"a checkout through pnpm", "", "pnpm dlx rimraf {repo}", keep.Checkout, "{repo}", "override"},
		{"a checkout by its program file", "", "node_modules/.bin/rimraf {repo}", keep.Checkout, "{repo}", "override"},
		{"a checkout on purpose", "", "HOV_GUARD_REMOVE={repo} npx rimraf {repo}", "", "", ""},
		{"everything in a checkout", "{repo}", "npx rimraf .", keep.Checkout, "{repo}", "override"},
		{"build folders", "{repo}", "npx rimraf dist node_modules", "", "", ""},
		{"a folder in a variable", "", `npx rimraf "$DIST"`, "", "", ""},
		{"a script with that name", "", "pnpm run rimraf ~", "", "", ""},
		{"installing it", "{repo}", "pnpm add rimraf", "", "", ""},
	})
}

func TestDecideFindThatRunsRm(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"every file in home", "", `find ~ -type f -exec rm {} +`, keep.Home, "{home}", "fixed"},
		{"every file in home, one at a time", "", `find ~ -type f -exec rm -f {} \;`, keep.Home, "{home}", "fixed"},
		{"every file in a checkout", "", `find {repo} -type f -exec rm -- {} +`, keep.Checkout, "{repo}", ""},
		{"every file in a checkout, past the stand-in", "", `find {repo} -type f -exec /bin/rm {} +`, keep.Checkout, "{repo}", ""},
		{"every file in home, by a longer path", "", `find ~ -type f -exec rm -f ./{} \;`, keep.Home, "{home}", "fixed"},
		{"every file in a checkout, from its own folder", "", `find {repo} -type f -execdir rm -f ./{} \;`, keep.Checkout, "{repo}", ""},
		{"every file in a checkout, the braces escaped", "", `find {repo} -type f -exec rm -f \{\} \;`, keep.Checkout, "{repo}", ""},
		{"every file in a checkout, below a folder in a variable", "", `find {repo} -type f -exec rm -f "$PWD/{}" \;`, keep.Checkout, "{repo}", ""},
		{"every file that is asked about", "", `find ~ -type f -ok rm {} \;`, keep.Home, "{home}", "fixed"},
		{"picked by name", "", `find ~ -name '*.tmp' -exec rm {} +`, "", "", ""},
		{"picked by age", "", `find {repo} -type f -mtime +30 -exec rm {} +`, "", "", ""},
		{"picked by a program first", "", `find {repo} -type f -exec grep -q x {} \; -exec rm {} \;`, "", "", ""},
		{"one name in each folder", "", `find {repo} -type d -exec rm -f {}/.DS_Store \;`, "", "", ""},
		{"what lies beside each file", "", `find {repo} -type f -exec rm -f {}.orig \;`, "", "", ""},
		{"in scratch", "", `find {root}/tmp/job -type f -exec rm {} +`, "", "", ""},
		{"in a folder nobody can read", "", `find "$DIR" -type f -exec rm {} +`, ruleUnchecked, "", ""},
		{"with folders, which the stand-in checks", "", `find "$DIR" -mindepth 1 -maxdepth 1 -exec rm -rf {} +`, "", "", ""},
		{"everything in a checkout, a folder at a time", "{repo}", `find . -exec rm -rf {} \;`, keep.Checkout, "{repo}", ""},
		{"everything in home, a folder at a time", "", `find ~ -mindepth 1 -maxdepth 1 -exec rm -r {} \;`, keep.Home, "{home}", "fixed"},
		{"the same inside another shell", "{repo}", `bash -c 'find . -exec rm -rf {} \;'`, keep.Checkout, "{repo}", ""},
		{"all but the history", "{repo}", `find . -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +`, "", "", ""},
		{"all but the history, which find does not enter", "{repo}", `find . -name .git -prune -o -exec rm -rf {} \;`, "", "", ""},
		{"all but what is in the history", "{repo}", `find . ! -path './.git/*' -exec rm -rf {} \;`, "", "", ""},
		{"all but one name, which find enters", "{repo}", `find . ! -name .git -exec rm -rf {} \;`, keep.Checkout, "{repo}", ""},
		{"all but a name that starts like it", "{repo}", `find . ! -name .gitignore -exec rm -rf {} +`, keep.Checkout, "{repo}", ""},
		{"all but another folder", "{repo}", `find . -name .github -prune -o -exec rm -rf {} \;`, keep.Checkout, "{repo}", ""},
		{"all of home but its history", "{home}", `find . ! -path './.git*' -exec rm -rf {} \;`, keep.Home, "{home}", "fixed"},
		{"folders picked by name", "{repo}", `find . -type d -name __pycache__ -exec rm -rf {} +`, "", "", ""},
		{"one folder in each", "{repo}", `find . -maxdepth 1 -type d -exec rm -rf {}/dist \;`, "", "", ""},
		{"folders in scratch", "", `find {root}/tmp/job -mindepth 1 -exec rm -rf {} +`, "", "", ""},
		{"on purpose", "", `HOV_GUARD_REMOVE={repo} find {repo} -exec rm -rf {} \;`, "", "", ""},
	})
}
