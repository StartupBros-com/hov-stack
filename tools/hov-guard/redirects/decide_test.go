package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"os/exec"
	"strings"
	"testing"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// lab is an invented machine: a home folder with a real Git checkout in it, a scratch
// root, and two disks that exist only as answers. Nothing in it is run or removed; the
// decide mode only answers.
type lab struct {
	root, home, repo string
	where            keep.Where
}

func newLab(t *testing.T) lab {
	t.Helper()
	if _, err := exec.LookPath("git"); err != nil {
		// CI sets this where a skipped test would read as a passed one.
		if os.Getenv("HOV_GUARD_TEST_NEEDS_ROOT") == "1" {
			t.Fatal("git is not installed, and this run may not skip")
		}
		t.Skip("git is not installed")
	}
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	l := lab{root: root, home: root + "/home/user"}
	l.repo = l.home + "/SITES/repo-a"
	for _, file := range []string{
		l.repo + "/README.md", l.repo + "/src/main.c", l.repo + "/node_modules/pkg/index.js",
		l.home + "/notes.txt", l.home + "/.ssh/id", l.home + "/plain/a/b.txt", l.home + "/build/out.o",
		root + "/tmp/job/x.txt", root + "/data/keep.txt",
	} {
		if err := os.MkdirAll(filepath.Dir(file), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(file, []byte("work\n"), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	for _, args := range [][]string{{"init", "-q", "-b", "main"}, {"add", "README.md"}, {"commit", "-q", "-m", "first"}} {
		cmd := exec.Command("git", append([]string{"-C", os.Native(l.repo)}, args...)...)
		cmd.Env = append(os.Environ(), "HOME=/nonexistent", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null",
			"GIT_AUTHOR_NAME=t", "GIT_AUTHOR_EMAIL=t@example.com", "GIT_COMMITTER_NAME=t", "GIT_COMMITTER_EMAIL=t@example.com")
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}
	l.where = keep.Where{Home: l.home, Scratch: []string{root + "/tmp"}}
	return l
}

// The rm stand-in cannot see redirects or SQL. Check both hook environments.
func checkEffect(t *testing.T, command, rule string) {
	t.Helper()
	for _, noStandIn := range []bool{false, true} {
		a := newDecider().decide(request{Command: command, NoStandIn: noStandIn})
		if rule == "" {
			if a.Decision != "allow" || a.Rule != "" {
				t.Errorf("%q: want allow, got %+v", command, a)
			}
		} else if a.Decision != "deny" || !a.Fixed || a.Rule != rule || a.Message == "" || a.Target != "" || strings.Contains(a.Message, "private_sample") {
			t.Errorf("%q: want fixed %s without command details, got %+v", command, rule, a)
		}
	}
}

func TestDecideSensitiveWorkingDirectory(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"relative metadata", "{repo}", `cd .git && : > HEAD`, "protected_write", "", "fixed"},
		{"already in metadata", "{repo}/.git", `: > HEAD`, "protected_write", "", "fixed"},
		{"in key directory", "{home}", `cd .ssh && echo x > id`, "protected_write", "", "fixed"},
		{"redirect before cd", "{repo}/.git", `cd .. > HEAD`, "protected_write", "", "fixed"},
		{"left metadata", "{repo}/.git", `cd .. && : > HEAD`, "", "", ""},
		{"outside metadata", "{repo}/.git", `: > ../report`, "", "", ""},
		{"home not cwd", "{repo}/.git", `: > "$HOME/report"`, "", "", ""},
		{"unknown destination", "{repo}/.git", `: > "$OUT"`, "", "", ""},
		{"different working folder", "{repo}", `(cd .git); : > HEAD`, "", "", ""},
	})
}

func TestDecideSQLBodiesAndShellExamples(t *testing.T) {
	procedure := `CREATE PROCEDURE sample_cleanup() LANGUAGE SQL BEGIN ATOMIC SELECT 1; DELETE FROM sample; END;`
	checkEffect(t, `psql -c '`+procedure+`'`, "")
	checkEffect(t, `psql -c '`+procedure+` DELETE FROM sample;'`, "sql")
	checkEffect(t, `psql -c 'CREATE OR REPLACE FUNCTION cleanup() RETURNS void LANGUAGE SQL BEGIN ATOMIC SELECT 1; DELETE FROM sample; END;'`, "")
	checkEffect(t, `psql -c 'BEGIN; DELETE FROM sample; COMMIT;'`, "sql")
	for _, flag := range []string{"-X", "--no-psqlrc"} {
		checkEffect(t, `psql `+flag+` -c 'DELETE FROM sample'`, "sql")
		checkEffect(t, `psql `+flag+` -c 'DELETE FROM sample WHERE id = 1'`, "")
	}
	checkEffect(t, `sqlite3 sample.db 'CREATE TRIGGER sample_log AFTER INSERT ON sample BEGIN SELECT 1; DELETE FROM scratch; END;'`, "")
	trigger := `CREATE TEMP TRIGGER log AFTER INSERT ON sample BEGIN SELECT 1; DELETE FROM scratch; END;`
	checkEffect(t, `sqlite3 sample.db '`+trigger+`'`, "")
	checkEffect(t, `sqlite3 sample.db '`+trigger+` DELETE FROM sample;'`, "sql")
	checkEffect(t, `mariadb -e 'DELETE FROM sample /*M! WHERE id = 1 */'`, "")
	checkEffect(t, `mariadb -e 'DELETE FROM sample /* WHERE id = 1 */'`, "sql")
	checkEffect(t, `bash -c $'printf "%s" "sort report > report"\n'`, "")
	checkEffect(t, `bash -c $'sort report > report\n'`, "input_truncated")
}

func TestDecideDirectEffects(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	if err := errors.Join(os.Mkdir(home+"/.ssh", 0o700), os.WriteFile(home+"/.ssh/private_sample", []byte("key\n"), 0o600)); err != nil {
		t.Fatal(err)
	}
	for _, cmd := range []string{
		`> .git/HEAD`, `: >| .git`, `echo x 2>repo/.git/config`, `printf x &> ~/.ssh/authorized_keys`,
		`cat > "$HOME/.ssh/private_sample"`, `sh -c 'printf x > .netrc'`, `printf x > .env`,
		`HOV_GUARD_REMOVE=/work printf x > /work/.git/index`,
	} {
		checkEffect(t, cmd, "protected_write")
	}
	for _, cmd := range []string{
		`env PGAPPNAME=demo psql -c 'DROP TABLE public.private_sample CASCADE;'`,
		`bash -c 'psql -c "TRUNCATE TABLE a, b RESTART IDENTITY"'`,
		`psql -d "$DB" -c 'DELETE FROM records'`, `mysql -e 'DROP TABLE IF EXISTS a, b'`,
		`echo 'DROP TABLE demo' | psql`, `sqlite3 demo.db -cmd 'DROP TABLE items'`,
		`sqlite3 :memory: "ATTACH 'sample.db' AS data; DELETE FROM data.items;"`,
	} {
		checkEffect(t, cmd, "sql")
	}
	for _, cmd := range []string{
		`echo ok >> .env`, `echo ok <> .git/HEAD`, `echo x 2>&1`, `cat .git/HEAD > copy`,
		`echo x > .gitignore`, `echo x > .env.example`, `echo x > /dev/stderr`, `> "$OUT"`,
		`cp .netrc copy`, `mv -T "$a" "$b"`, `printf '%s' 'example > .git/HEAD'`,
		`echo 'psql -c "DROP TABLE demo"'`, "cat <<'EOF'\npsql -c 'DROP TABLE demo'\nEOF",
		`psql -c 'TRUNCATE TABLE x WHERE id = 1'`, `psql -c 'DROP TABLE a and then b'`,
		`psql -c 'DROP TABLE missing.'`, `psql -c 'DELETE FROM items LIMIT 1'`,
		`sqlite3 demo.db 'TRUNCATE example'`, `sqlite3 :memory: 'DROP TABLE IF EXISTS demo'`,
		`echo 'DROP TABLE demo' | xargs psql`, `echo 'DROP TABLE demo' | (echo ok; psql -c 'select 1')`,
		`bash -c "sort $one > $two"`, `echo ok > scratch/report`, `cat file | (cd other && sort >file)`,
	} {
		checkEffect(t, cmd, "")
	}
}

// The two disks: one mounted, one not.
func fakeDevice(path string) (bool, string) {
	switch path {
	case "/dev/fake0":
		return true, "It is mounted at /, so it is in use."
	case "/dev/fake1":
		return true, ""
	}
	return false, ""
}

func (l lab) decider() *decider {
	d := &decider{where: l.where, homeVar: l.home, device: fakeDevice}
	d.removal = l.where.Removal
	return d
}

func (l lab) fill(text string) string {
	return strings.NewReplacer("{root}", l.root, "{home}", l.home, "{repo}", l.repo).Replace(text)
}

type decideCase struct {
	name    string
	cwd     string // "" is the lab's root
	command string
	rule    string // "" lets the command run
	target  string // the folder a refusal is about, "" when it names none
	fixed   string // "fixed", "override", or "" for either
}

func (l lab) check(t *testing.T, cases []decideCase) {
	t.Helper()
	for _, c := range cases {
		cwd := l.root
		if c.cwd != "" {
			cwd = l.fill(c.cwd)
		}
		a := l.decider().decide(request{Command: l.fill(c.command), Cwd: cwd})
		want := "allow"
		if c.rule != "" {
			want = "deny"
		}
		switch {
		case a.Decision != want || a.Rule != c.rule:
			t.Errorf("%s: %q gave %s %q, want %s %q\n%s", c.name, c.command, a.Decision, a.Rule, want, c.rule, a.Message)
		case a.Target != l.fill(c.target):
			t.Errorf("%s: %q is about %q, want %q", c.name, c.command, a.Target, l.fill(c.target))
		case c.fixed == "fixed" && !a.Fixed, c.fixed == "override" && a.Fixed:
			t.Errorf("%s: %q gave fixed=%v, want %s", c.name, c.command, a.Fixed, c.fixed)
		case want == "deny" && !strings.HasPrefix(a.Message, "hov-guard refused this command before it ran."):
			t.Errorf("%s: the refusal opens with %q", c.name, a.Message)
		case strings.Contains(a.Message, keep.Named+"=") && !strings.Contains(a.Message, "Look at what it holds before you delete it") && !strings.Contains(a.Message, `test -s "$f" && `+keep.Named) && !strings.Contains(a.Message, `"$f" -- --mirror && `+keep.Named):
			t.Errorf("%s: the refusal prints a way past it that neither copies nor looks first: %q", c.name, a.Message)
		}
	}
}

func TestDecideRemovalsWrittenOut(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"home by tilde", "", "rm -rf ~", keep.Home, "{home}", "fixed"},
		{"home by variable", "", `rm -rf "$HOME"`, keep.Home, "{home}", "fixed"},
		{"home with a slash", "", "rm -rf ${HOME}/", keep.Home, "{home}", "fixed"},
		{"a checkout", "", "rm -rf {repo}", keep.Checkout, "{repo}", "override"},
		{"a checkout below home", "", "rm -fr $HOME/SITES/repo-a", keep.Checkout, "{repo}", "override"},
		{"a checkout on purpose, ~ in quotes", "", "HOV_GUARD_REMOVE='~/SITES/repo-a' /bin/rm -rf {repo}", "", "", ""},
		{"a checkout on purpose, second in the list", "", `HOV_GUARD_REMOVE="$HOME/build:$HOME/SITES/repo-a" /bin/rm -rf {repo}`, "", "", ""},
		{"a checkout on purpose, ~ under another home", "", "HOME=/x HOV_GUARD_REMOVE='~/SITES/repo-a' /bin/rm -rf {repo}", keep.Checkout, "{repo}", "override"},
		{"a checkout on purpose, ~ under an exported home", "", "export HOME=/x; export HOV_GUARD_REMOVE='~/SITES/repo-a'; /bin/rm -rf {repo}", keep.Checkout, "{repo}", "override"},
		{"a checkout by a relative path", "{repo}/src", "rm -r ../../repo-a", keep.Checkout, "{repo}", ""},
		{"its history", "{repo}", "rm -rf .git", keep.History, "{repo}/.git", ""},
		{"a folder of checkouts", "", "rm --recursive {home}/SITES", keep.Checkouts, "{home}/SITES", ""},
		{"keys", "", "rm -rf ~/.ssh", keep.Account, "{home}/.ssh", ""},
		{"the root", "", "rm -rf /", keep.System, "/", "fixed"},
		{"a system folder", "", "rm -rf /usr", keep.System, "/usr", "fixed"},
		{"a build folder", "", "rm -r -f {repo}/node_modules", "", "", ""},
		{"a build folder from inside", "{repo}", "rm -rf node_modules", "", "", ""},
		{"scratch", "", "rm -rf {root}/tmp/job", "", "", ""},
		{"a plain folder", "", "rm -rf ~/plain ~/build", "", "", ""},
		{"not recursive", "{home}", "rm notes.txt", "", "", ""},
		{"a folder that is not there", "", "rm -rf {home}/gone", "", "", ""},
		{"rm refuses a dot itself", "{repo}", "rm -rf .", "", "", ""},
		// A path nobody can read here is judged when it has become a path.
		{"a variable is left to the run", "", `rm -rf "$TARGET"`, "", "", ""},
		{"a substitution is left to the run", "", "rm -rf $(cat list)", "", "", ""},
		// Words that only mention a removal run nothing.
		{"an argument that mentions rm", "", `git commit -m "rm -rf ~ fixed"`, "", "", ""},
		{"a search for it", "", "grep -r 'rm -rf /' .", "", "", ""},
		{"an echo", "", `echo "terraform destroy"`, "", "", ""},
	})
}

func TestDecideEverythingInAFolder(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"star in a checkout", "{repo}", "rm -rf *", keep.Checkout, "{repo}", ""},
		{"dot star in a checkout", "{repo}", "rm -rf ./*", keep.Checkout, "{repo}", ""},
		{"star after cd", "", "cd {repo} && rm -rf *", keep.Checkout, "{repo}", ""},
		{"star in a subshell", "", "(cd {repo} && rm -rf *)", keep.Checkout, "{repo}", ""},
		{"star at home", "{home}", "rm -rf *", keep.Home, "{home}", "fixed"},
		{"home star", "", "rm -rf ~/*", keep.Home, "{home}", "fixed"},
		{"home variable star", "", `rm -rf "$HOME"/*`, keep.Home, "{home}", "fixed"},
		{"star in a build folder", "", "rm -rf {repo}/node_modules/*", "", "", ""},
		{"star after two cds", "", "cd {repo} && cd node_modules && rm -rf ./*", "", "", ""},
		{"star in scratch", "{root}/tmp/job", "rm -rf *", "", "", ""},
		// From a folder nobody can name, a plain rm is still checked when it runs.
		{"star after a cd that cannot be read", "{repo}", `cd "$X" && rm -rf *`, "", "", ""},
		{"a path written out after it", "", `cd "$X"; rm -rf {repo}`, keep.Checkout, "{repo}", ""},
	})
}

func TestDecideRemovalsNothingElseChecks(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"sudo, written out", "", "sudo rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"sudo, home", "", "sudo rm -rf ~", keep.Home, "{home}", "fixed"},
		{"sudo, a variable", "", `sudo rm -rf "$TARGET"`, ruleUnchecked, "", "override"},
		{"sudo with a user", "", "sudo -u root rm -rf $DIR", ruleUnchecked, "", ""},
		{"sudo with a user attached", "", "sudo -udeploy rm -rf $DIR", ruleUnchecked, "", ""},
		{"sudo, scratch", "", "sudo -n rm -rf {root}/tmp/job", "", "", ""},
		{"sudo, a build folder", "", "sudo rm -rf {repo}/node_modules", "", "", ""},
		{"sudo, star from an unknown folder", "", `cd "$X" && sudo rm -rf *`, ruleUnchecked, "", ""},
		{"doas", "", "doas rm -rf $DIR", ruleUnchecked, "", ""},
		{"a full path to rm", "", `/bin/rm -rf "$X"`, ruleUnchecked, "", ""},
		{"a full path, written out", "", "/bin/rm -rf {repo}/node_modules", "", "", ""},
		{"command -p", "", "command -p rm -rf $X", ruleUnchecked, "", ""},
		{"command alone still uses PATH", "", "command rm -rf $X", "", "", ""},
		{"env -i", "", "env -i rm -rf $X", ruleUnchecked, "", ""},
		{"env with a setting", "", "env FOO=1 rm -rf $X", "", "", ""},
		{"env that replaces PATH", "", "env PATH=/usr/bin rm -rf $X", ruleUnchecked, "", ""},
		{"exec -c", "", "exec -c rm -rf $X", ruleUnchecked, "", ""},
		{"the switch, off", "", "HOV_GUARD_RM=off rm -rf $X", ruleUnchecked, "", ""},
		{"the switch, off, written out", "", "HOV_GUARD_RM=off rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"PATH replaced for one command", "", "PATH=/usr/bin:/bin rm -rf $X", ruleUnchecked, "", ""},
		{"PATH added to", "", `PATH="/opt/x:$PATH" rm -rf $X`, "", "", ""},
		{"PATH replaced for the rest", "", "export PATH=/usr/bin; rm -rf $X", ruleUnchecked, "", ""},
		{"PATH replaced with no export", "", "PATH=/usr/bin\nrm -rf $X", ruleUnchecked, "", ""},
		{"busybox", "", "busybox rm -rf $X", ruleUnchecked, "", ""},
		{"xargs", "", "printf x | xargs rm -rf", "", "", ""},
		{"xargs under sudo", "", "printf x | sudo xargs rm -rf", ruleUnchecked, "", ""},
		{"xargs with a mark under sudo", "", "printf x | sudo xargs -I{} rm -rf {}", ruleUnchecked, "", ""},
		{"timeout and nice", "", "timeout 5 nice -n 10 sudo rm -rf $X", ruleUnchecked, "", ""},
		{"a loop", "", `for d in a b; do sudo rm -rf "$d"; done`, ruleUnchecked, "", ""},
		{"sudo that only lists", "", "sudo -l rm -rf $X", "", "", ""},
		{"env with a bare dash", "", "env - rm -rf $X", ruleUnchecked, "", ""},
		{"env with a bare dash, written out", "", "env - rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"sudo from the folder it runs in", "{repo}", "sudo rm -rf node_modules", "", "", ""},
		{"sudo as a login shell starts elsewhere", "{repo}", "sudo -i rm -rf node_modules", ruleUnchecked, "", ""},
		{"sudo --login starts elsewhere", "{repo}", "sudo --login rm -rf node_modules", ruleUnchecked, "", ""},
	})
}

// A word of a wrapper that is not written out is a setting, an option or the word the
// wrapper takes first. None of them hides the program that comes after it.
func TestDecideWrapperWordsNotWrittenOut(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"sudo hands PATH on", "", "sudo PATH=$PATH rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"sudo env hands PATH on", "", `sudo env PATH="$PATH" rm -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"a setting from a variable", "", "sudo FOO=$BAR rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"a setting in double quotes", "", `sudo env "FOO=$X" rm -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"a setting in single quotes", "", "sudo 'FOO=bar' rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"a setting from a substitution", "", "sudo FOO=$(id -u) rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"a setting with a space in it", "", `sudo FOO="a $B" BAR=c rm -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"a setting with its name in quotes", "", `sudo "FOO"=bar rm -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"a setting with quotes inside its name", "", `env F'OO'=1 sudo rm -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"two settings after an option", "", "sudo -E PATH=$PATH HOME=$HOME rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"env with a setting, rm by its full path", "", "env FOO=$BAR /bin/rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"a time limit from a variable", "", `sudo timeout "$T" rm -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"a time limit before sudo", "", "timeout $T sudo rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"options from a variable", "", "sudo ${SUDO_OPTS} rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"options from a bare variable", "", "sudo $FLAGS rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"an option whose value is a variable", "", `sudo --user="$U" rm -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"a setting, then a folder nobody can read", "", `sudo FOO=$BAR rm -rf "$DIR"`, ruleUnchecked, "", ""},
		{"a quoted setting that replaces PATH", "", `env "PATH=/usr/bin" rm -rf $X`, ruleUnchecked, "", ""},
		// The same spellings on what may be removed, or on another program, still pass.
		{"PATH handed on, scratch", "", "sudo PATH=$PATH rm -rf {root}/tmp/job", "", "", ""},
		{"PATH handed on, another program", "", "sudo PATH=$PATH apt-get install -y jq", "", "", ""},
		{"options from a variable, another program", "", "sudo ${SUDO_OPTS} systemctl restart nginx", "", "", ""},
		{"a time limit, plain rm", "", `timeout "$T" rm -rf "$DIR"`, "", "", ""},
		{"a setting, a build folder", "", "env FOO=$BAR rm -rf {repo}/node_modules", "", "", ""},
		{"a quoted setting, plain rm", "", `env "FOO=$X" rm -rf $DIR`, "", "", ""},
		// A variable in front of sudo is taken for options of the wrapper before it.
		{"env options from a variable, then sudo", "", "env $FLAGS sudo rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"nice options from a variable, then sudo", "", "nice $X sudo rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"xargs options from a variable, then sudo", "", "xargs $X sudo rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"a program from a variable, then a plain rm", "", `nohup $RUNNER rm -rf "$DIR"`, "", "", ""},
		{"a program from a variable and nothing else", "", `exec "$@"`, "", "", ""},
		// So is a variable anywhere else between a wrapper and the program it runs.
		{"a variable after a setting, then sudo", "", "env FOO=1 $X sudo rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"a variable after sudo's setting", "", "sudo FOO=1 $X rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"a variable after the end of sudo's options", "", "sudo -- $X rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"a variable after the end of env's options", "", "env -- $X sudo rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"an option in quotes with a variable in it", "", `sudo "-u$W" rm -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"a variable after a setting, another program", "", "sudo FOO=1 $X systemctl restart nginx", "", "", ""},
		{"a quoted program after a setting", "", `env FOO=1 "$BIN" --clean`, "", "", ""},
		// Options of env that are one variable may be -i, which empties PATH, so the rm
		// it runs may not be the stand-in.
		{"env options nobody can read, a folder nobody can read", "", `env $FLAGS rm -rf "$DIR"`, ruleUnchecked, "", ""},
		{"env options nobody can read, the checkout", "", "env $FLAGS rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"env options nobody can read, a build folder", "", "env $FLAGS rm -rf {repo}/node_modules", "", "", ""},
		// A program held in a variable is not read (README, "What it does not see").
		{"the program in a variable", "", `sudo "$CMD" -rf {repo}`, "", "", ""},
	})
}

// Outside quotes, a backslash in front of an ordinary character is that character: the
// shell removes the backslash before it looks the program up.
func TestDecideBackslashedWords(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"rm past an alias, under sudo", "", `sudo \rm -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"a backslash inside the name", "", `sudo r\m -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"sudo past an alias", "", `\sudo rm -rf $DIR`, ruleUnchecked, "", ""},
		{"a full path with one", "", `/bin/\rm -rf $DIR`, ruleUnchecked, "", ""},
		{"an option with one", "", `sudo rm -r\f {repo}`, keep.Checkout, "{repo}", ""},
		{"a name in dollar quotes", "", `sudo $'rm' -rf {repo}`, keep.Checkout, "{repo}", ""},
		{"find past an alias", "", `\find {repo} -delete`, keep.Checkout, "{repo}", ""},
		{"terraform past an alias", "", `\terraform destroy -auto-approve`, ruleCloud, "", "fixed"},
		{"a folder with one", "", `sudo rm -rf {home}/SITES/repo\-a`, keep.Checkout, "{repo}", ""},
		// The same spellings on what may be removed still pass.
		{"rm past an alias, a build folder", "", `\rm -rf {repo}/node_modules`, "", "", ""},
		{"rm past an alias, under sudo, scratch", "", `sudo \rm -rf {root}/tmp/job`, "", "", ""},
		{"a space kept by a backslash", "", `sudo rm -rf {root}/tmp/job/a\ b`, "", "", ""},
		{"a pattern kept from the shell", "", `find . -name \*.tmp -delete`, "", "", ""},
		{"rm past an alias, a folder nobody can read", "", `\rm -rf "$DIR"`, "", "", ""},
	})
}

// A path under /proc/self names whatever the process that opens it is doing, so the
// check cannot say what it is. Where nothing looks again, that is refused.
func TestDecidePathsOnlyTheRunCanName(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"the folder sudo runs in", "{repo}", "sudo rm -rf /proc/self/cwd", ruleUnchecked, "", ""},
		{"a path through it", "{repo}", "sudo rm -rf /proc/self/cwd/../repo-a", ruleUnchecked, "", ""},
		{"with a doubled slash", "{repo}", "sudo rm -rf /proc//self/cwd", ruleUnchecked, "", ""},
		{"find from it", "{repo}", "sudo find /proc/thread-self/cwd -delete", ruleUnchecked, "", ""},
		{"with a dot in the path", "{repo}", "sudo rm -rf /proc/./self/cwd", ruleUnchecked, "", ""},
		{"with a way round in the path", "{repo}", "sudo rm -rf /proc/../proc/self/cwd", ruleUnchecked, "", ""},
		{"a cd into it", "{repo}", "cd /proc/self/cwd && sudo rm -rf x", ruleUnchecked, "", ""},
		{"a cd through it", "{repo}", "cd /proc/self/cwd/.. && sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"started in it", "/proc/self/cwd", "sudo rm -rf x", ruleUnchecked, "", ""},
		// /dev/fd is a link into /proc/self, so `..` out of it is /proc/self.
		{"through the list of open files", "{home}/SITES", "sudo rm -rf /dev/fd/../cwd/repo-a", ruleUnchecked, "", ""},
		{"find through the list of open files", "{home}/SITES", "sudo find /dev/fd/../cwd/repo-a -delete", ruleUnchecked, "", ""},
		{"two steps out of the folder it runs in", "{repo}", "sudo rm -rf /proc/self/cwd/../../SITES/repo-a", ruleUnchecked, "", ""},
		{"a plain rm is checked when it runs", "{repo}", "rm -rf /proc/self/cwd", "", "", ""},
	})
}

// Out of a link, the shell's `cd ..` goes to the folder the link is in and the
// system's goes to the folder above what the link points at. Which one a script gets
// depends on -P, on `set -P` and on whether its shell was handed a name for the folder
// (under `env -i` and sudo it is not). So the script is placed only where both lead to
// the same folder.
func TestDecideFoldersReachedThroughALink(t *testing.T) {
	if host.Windows {
		t.Skip("Windows takes `..` out of a path without looking where a link leads")
	}
	l := newLab(t)
	// A link next to the checkout that points into scratch, and one in scratch that
	// points at the checkout.
	if err := os.Symlink(l.root+"/tmp/job", l.home+"/SITES/scratch"); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(l.repo, l.root+"/tmp/toRepo"); err != nil {
		t.Fatal(err)
	}
	l.check(t, []decideCase{
		{"back out of a link", "", "cd {home}/SITES/scratch && cd .. && sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"back out of a link, in one step", "", "cd {home}/SITES/scratch/.. && sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"back out of a link, started inside it", "{home}/SITES/scratch", "cd .. && sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"cd -L after -P counts", "{home}/SITES/scratch", "cd -P -L .. && sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"a sub-shell", "{home}/SITES/scratch", "(cd .. && sudo rm -rf repo-a)", ruleUnchecked, "", ""},
		{"an inner shell", "{home}/SITES/scratch", "bash -c 'cd .. && sudo rm -rf repo-a'", ruleUnchecked, "", ""},
		{"an inner shell under sudo", "{home}/SITES/scratch", "sudo bash -c 'cd .. && rm -rf job'", ruleUnchecked, "", ""},
		// The other way round: the name leads to scratch and the folder to the checkout.
		{"out of a link to the checkout", "", "cd {root}/tmp/toRepo && cd .. && sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"started in a link to the checkout", "{root}/tmp/toRepo", "cd .. && sudo rm -rf repo-a/src", ruleUnchecked, "", ""},
		{"an inner shell with no name for the folder", "", "cd {root}/tmp/toRepo && env -i bash -c 'cd .. && rm -rf repo-a'", ruleUnchecked, "", ""},
		{"an inner shell under sudo, link to the checkout", "{root}/tmp/toRepo", "sudo bash -c 'cd .. && rm -rf repo-a'", ruleUnchecked, "", ""},
		{"set -P", "{root}/tmp", "set -P; cd toRepo && cd .. && sudo rm -rf repo-a", ruleUnchecked, "", ""},
		// Inside the link there is one answer, and a program's own `..` is the system's.
		{"inside the link", "", "cd {home}/SITES/scratch && sudo rm -rf x.txt", "", "", ""},
		{"the program's own ..", "", "cd {home}/SITES/scratch && sudo rm -rf ../job", "", "", ""},
		{"the program's own .., started inside it", "{root}/tmp/toRepo", "sudo rm -rf ../repo-a", keep.Checkout, "{repo}", ""},
		{"inside a link to the checkout", "", "cd {root}/tmp/toRepo && sudo rm -rf *", keep.Checkout, "{repo}", ""},
		// With -P there is one answer too.
		{"cd -P goes to the real folder", "", "cd -P {home}/SITES/scratch && cd .. && sudo rm -rf job", "", "", ""},
		{"cd -P, then a name beside the link", "", "cd -P {home}/SITES/scratch && cd .. && sudo rm -rf repo-a", "", "", ""},
		{"cd -P .. from inside the link", "{home}/SITES/scratch", "cd -P .. && sudo rm -rf repo-a", "", "", ""},
		{"cd -P into a link to the checkout", "", "cd -P {root}/tmp/toRepo && cd .. && sudo rm -rf repo-a", keep.Checkout, "{repo}", ""},
		// No link in the way: both answers are the same folder.
		{"up and down with no link", "{repo}/src", "cd .. && sudo rm -rf node_modules", "", "", ""},
		{"up twice with no link", "{repo}/src", "cd ../.. && sudo rm -rf repo-a", keep.Checkout, "{repo}", ""},
	})
}

// A cd through a folder that is not there fails in the shell, whatever the path comes
// to once its `..` is taken out, and the script stays where it was.
func TestDecideFoldersACdCannotReach(t *testing.T) {
	if host.Windows {
		t.Skip("Windows takes `..` out of a path without looking where a link leads")
	}
	l := newLab(t)
	if err := os.Symlink(l.root+"/tmp/nowhere", l.root+"/tmp/dangling"); err != nil {
		t.Fatal(err)
	}
	l.check(t, []decideCase{
		{"through a missing folder", "{home}/SITES", "cd {root}/tmp/nope/.. ; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"through a file", "{home}/SITES", "cd {root}/tmp/job/x.txt/.. ; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"through a link to nothing", "{home}/SITES", "cd {root}/tmp/dangling/.. ; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"through a missing folder, by a relative path", "{repo}", "cd nope/.. ; sudo rm -rf ../repo-a", ruleUnchecked, "", ""},
		{"through a missing folder, with -P", "{home}/SITES", "cd -P {root}/tmp/nope/.. ; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"through a folder that is there", "{home}/SITES", "cd {root}/tmp/job/.. ; sudo rm -rf repo-a", "", "", ""},
		// bash refuses an option cd does not have and stays where it was.
		{"an option cd does not have", "{home}/SITES", "cd -n {root}/tmp/job; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"a slip for -P", "{home}/SITES", "cd -p {root}/tmp/job; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"one it has among them", "{home}/SITES", "cd -Px {root}/tmp/job; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"the options it has", "{home}/SITES", "cd -Pe {root}/tmp/job; sudo rm -rf repo-a", "", "", ""},
		{"-L and then the folder", "{home}/SITES", "cd -L {root}/tmp/job; sudo rm -rf x.txt", "", "", ""},
	})
}

// pushd -n and popd -n change the list of folders and leave the shell where it is.
func TestDecideFolderListsThatDoNotMove(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"pushd -n", "{home}/SITES", "pushd -n {root}/tmp/job && sudo rm -rf repo-a", keep.Checkout, "{repo}", ""},
		{"popd -n", "{home}/SITES", "popd -n; sudo rm -rf repo-a", keep.Checkout, "{repo}", ""},
		{"pushd moves", "{home}/SITES", "pushd {root}/tmp && sudo rm -rf job", "", "", ""},
		{"popd goes somewhere nobody knows", "{home}/SITES", "popd; sudo rm -rf repo-a", ruleUnchecked, "", ""},
	})
}

// A word that reads HOME=... leaves ~ unknown where something takes it as a setting.
// In quotes that is a word handed to env, sudo, export and the like; the same text
// handed to echo or grep is only text.
func TestDecideWordsThatLookLikeAHomeSetting(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"echo of the setting", "", `echo "HOME=$HOME"; sudo rm -rf ~/build`, "", "", ""},
		{"echo in single quotes", "", `echo 'HOME=/x'; sudo rm -rf ~/build`, "", "", ""},
		{"printf of the setting", "", `printf "HOME=%s\n" "$HOME"; sudo rm -rf ~/build`, "", "", ""},
		{"grep for the setting", "", `grep "HOME=" ~/.bashrc; sudo rm -rf ~/build`, "", "", ""},
		{"export in quotes", "", `export "HOME=/x"; sudo rm -rf ~/SITES/repo-a`, ruleUnchecked, "", ""},
		{"env in quotes", "", `env "HOME=/x" bash -c 'sudo rm -rf ~/SITES/repo-a'`, ruleUnchecked, "", ""},
		{"sudo in quotes", "", `sudo "HOME=/x" bash -c 'rm -rf ~/SITES/repo-a'`, ruleUnchecked, "", ""},
		{"env behind another wrapper", "", `nice env 'HOME=/x' bash -c 'sudo rm -rf ~/SITES/repo-a'`, ruleUnchecked, "", ""},
		{"env past an alias", "", `\env "HOME=/x" bash -c 'sudo rm -rf ~/SITES/repo-a'`, ruleUnchecked, "", ""},
		{"env in quotes of its own", "", `"env" "HOME=/x" bash -c 'sudo rm -rf ~/SITES/repo-a'`, ruleUnchecked, "", ""},
		{"the name in quotes", "", `env 'HOME'=/x bash -c 'sudo rm -rf ~/SITES/repo-a'`, ruleUnchecked, "", ""},
		{"the name and the value in quotes", "", `env "HOME"="/x" bash -c 'sudo rm -rf ~/SITES/repo-a'`, ruleUnchecked, "", ""},
		{"quotes inside the name", "", `env HO"ME=/x" bash -c 'sudo rm -rf ~/SITES/repo-a'`, ruleUnchecked, "", ""},
		{"export with the name in quotes", "", `export "HOME"=/x; sudo rm -rf ~/SITES/repo-a`, ruleUnchecked, "", ""},
		{"echo with the name in quotes", "", `echo "HOME"=/x; sudo rm -rf ~/build`, "", "", ""},
		{"no setting at all", "", "sudo rm -rf ~/SITES/repo-a", keep.Checkout, "{repo}", ""},
	})
}

// With CDPATH set, a cd to a plain name goes to the first folder on that list that
// holds the name, which may not be the one below where the script is.
func TestDecideFoldersCDPATHMayChoose(t *testing.T) {
	l := newLab(t)
	// The same name in scratch, where the script starts, and beside the checkout.
	if err := os.MkdirAll(l.root+"/tmp/repo-a/src", 0o755); err != nil {
		t.Fatal(err)
	}
	l.check(t, []decideCase{
		{"set in the command", "{root}/tmp", "export CDPATH={home}/SITES; cd repo-a && sudo rm -rf *", ruleUnchecked, "", ""},
		{"set for one command", "{root}/tmp", "CDPATH={home}/SITES; cd repo-a && sudo rm -rf *", ruleUnchecked, "", ""},
		{"handed to an inner shell", "{root}/tmp", "env CDPATH={home}/SITES bash -c 'cd repo-a && sudo rm -rf *'", ruleUnchecked, "", ""},
		// A name that starts with a dot or a slash is not looked up on the list.
		{"a name led by a dot", "{root}/tmp", "export CDPATH={home}/SITES; cd ./repo-a && sudo rm -rf *", "", "", ""},
		{"a path written out in full", "{root}/tmp", "export CDPATH={home}/SITES; cd {root}/tmp/repo-a && sudo rm -rf *", "", "", ""},
		{"up one", "{root}/tmp/repo-a", "export CDPATH={home}/SITES; cd .. && sudo rm -rf job", "", "", ""},
		{"not set at all", "{root}/tmp", "cd repo-a && sudo rm -rf *", "", "", ""},
	})
	t.Setenv("CDPATH", l.home+"/SITES")
	l.check(t, []decideCase{
		{"set where the check runs", "{root}/tmp", "cd repo-a && sudo rm -rf *", ruleUnchecked, "", ""},
		{"set where the check runs, a name led by a dot", "{root}/tmp", "cd ./repo-a && sudo rm -rf *", "", "", ""},
	})
}

// A cd that may not run leaves the script in a folder nobody can name, so a removal
// after it is never placed in the folder the cd names.
func TestDecideFoldersThatMayNotBeEntered(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"a cd behind a test", "{home}/SITES", "[ -d nope ] && cd {root}/tmp; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"a cd behind a sourced file", "{home}/SITES", ". ./env.sh && cd {root}/tmp; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"a cd in an if", "{home}/SITES", "if [ -d nope ]; then cd {root}/tmp; fi; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"a cd behind an or", "{home}/SITES", "[ -d here ] || cd {root}/tmp; sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"no cd at all", "{home}/SITES", "[ -d nope ] && echo hi; sudo rm -rf repo-a", keep.Checkout, "{repo}", ""},
		{"a cd that leads the chain", "", "cd {repo} && sudo rm -rf node_modules", "", "", ""},
		{"a cd that leads the chain, then everything", "", "cd {repo} && sudo rm -rf *", keep.Checkout, "{repo}", ""},
		{"a cd later in the chain", "", "true && cd {repo} && sudo rm -rf *", keep.Checkout, "{repo}", ""},
		{"a cd later in the chain, then a build folder", "", "make && cd {repo} && sudo rm -rf node_modules", "", "", ""},
		{"a cd as the condition of an if", "", "if cd {repo}; then sudo rm -rf *; fi", keep.Checkout, "{repo}", ""},
		{"a cd as the condition of a while", "", "while cd {repo}; do sudo rm -rf *; break; done", keep.Checkout, "{repo}", ""},
		{"a loop that climbs", "{repo}/src", "for n in 1 2 3; do sudo rm -rf build; cd ..; done", ruleUnchecked, "", ""},
		{"a loop that stays", "{repo}/src", "for n in 1 2 3; do sudo rm -rf build; done", "", "", ""},
	})
}

// What a script does when its cd did not work runs in the folder it was in before, not
// in the one the cd names.
func TestDecideWhatRunsWhenACdFails(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"an rm for when the cd fails", "{home}/SITES", "cd {root}/tmp || sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"an rm for when the cd or the build fails", "{home}/SITES", "cd {root}/tmp && true || sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"a block for when the cd fails", "{home}/SITES", "cd {root}/tmp || { echo no; sudo rm -rf repo-a; }", ruleUnchecked, "", ""},
		{"a find for when the cd fails", "{repo}", "cd {root}/tmp || find . -delete", ruleUnchecked, "", ""},
		{"a cd turned around", "{home}/SITES", "! cd {root}/tmp && sudo rm -rf repo-a", ruleUnchecked, "", ""},
		{"an if on a cd turned around", "{home}/SITES", "if ! cd {root}/tmp; then sudo rm -rf repo-a; fi", ruleUnchecked, "", ""},
		{"a while on a cd turned around", "{home}/SITES", "while ! cd {root}/tmp; do sudo rm -rf repo-a; done", ruleUnchecked, "", ""},
		{"an until on a cd", "{home}/SITES", "until cd {root}/tmp; do sudo rm -rf repo-a; done", ruleUnchecked, "", ""},
		{"the else of an if on a cd", "{home}/SITES", "if cd {root}/tmp; then :; else sudo rm -rf repo-a; fi", ruleUnchecked, "", ""},
		{"cd or stop, then a build folder", "{root}/tmp/job", "cd {repo} || exit 1; sudo rm -rf node_modules", "", "", ""},
		{"cd or stop, then everything", "{root}/tmp/job", "cd {repo} || exit 1; sudo rm -rf *", keep.Checkout, "{repo}", ""},
		{"an until that stays", "{repo}/src", "until false; do sudo rm -rf build; break; done", "", "", ""},
		{"a test turned around", "{repo}/src", "! test -d nope && sudo rm -rf build", "", "", ""},
		{"a plain rm for when the cd fails is the stand-in's", "{home}/SITES", "cd {root}/tmp || rm -rf repo-a", "", "", ""},
		// A cd that follows one that failed starts from a folder nobody can name.
		{"a cd after the one that failed", "{repo}", "cd {root}/tmp/job || { cd ..; sudo rm -rf repo-a; }", ruleUnchecked, "", ""},
		{"a cd after the one that failed, in a sub-shell", "{repo}", "cd {root}/tmp/job || (cd .. && sudo rm -rf repo-a)", ruleUnchecked, "", ""},
		{"a cd in the body of an until", "{repo}", "until cd {root}/tmp/job; do cd ..; sudo rm -rf repo-a; done", ruleUnchecked, "", ""},
		{"a cd in a function", "{root}/tmp/job", "f() { cd ..; sudo rm -rf repo-a; }; cd {home}/SITES/repo-a && f", ruleUnchecked, "", ""},
		{"a cd in a function nobody calls here", "{root}/tmp/job", "f() { cd ..; sudo rm -rf repo-a; }", ruleUnchecked, "", ""},
	})
}

func TestDecideShellsInsideShells(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"bash -c", "", "bash -c 'rm -rf ~'", keep.Home, "{home}", "fixed"},
		{"sh -c under sudo", "", "sudo sh -c 'rm -rf /usr/lib'", keep.System, "/usr/lib", "fixed"},
		{"under sudo, home is another account's", "", "sudo bash -c 'rm -rf ~/x'", ruleUnchecked, "", ""},
		{"after sudo, home is this account's again", "", "sudo bash -c 'true'; rm -rf ~", keep.Home, "{home}", "fixed"},
		{"eval", "", `eval "rm -rf ~"`, keep.Home, "{home}", "fixed"},
		{"a here-document", "", "bash <<'EOF'\nrm -rf ~\nEOF", keep.Home, "{home}", "fixed"},
		{"a here-string with -s", "", "sh -s <<< 'sudo rm -rf $X'", ruleUnchecked, "", ""},
		{"a script that sets HOME", "", "HOME=/srv/x; rm -rf ~/SITES/repo-a", "", "", ""},
		{"a script file is not read", "", "bash ./cleanup.sh", "", "", ""},
		{"a condition", "", "if true; then rm -rf ~; fi", keep.Home, "{home}", "fixed"},
		{"an alternative", "", "true || rm -rf ~", keep.Home, "{home}", "fixed"},
		{"a function", "", "f() { rm -rf ~; }; f", keep.Home, "{home}", "fixed"},
		{"a substitution", "", "echo $(rm -rf ~)", keep.Home, "{home}", "fixed"},
		{"in the background", "", "rm -rf ~ &", keep.Home, "{home}", "fixed"},
		{"a pipeline", "", "yes | rm -rf {repo}", keep.Checkout, "{repo}", ""},
	})
}

// A script in double quotes, or in a here-document with a bare end word, is filled in
// by the outer shell before the inner one reads it.
func TestDecideScriptsTheOuterShellFillsIn(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"escaped quotes around a checkout", "", `sudo sh -c "rm -rf \"{repo}\""`, keep.Checkout, "{repo}", "override"},
		{"escaped quotes around scratch", "", `sudo sh -c "rm -rf \"{root}/tmp/job\""`, "", "", ""},
		{"a variable under sudo", "", `sudo sh -c "rm -rf \"$DIR\""`, ruleUnchecked, "", ""},
		{"a variable inside the inner single quotes", "", `sudo bash -c "rm -rf '$DIR'"`, ruleUnchecked, "", ""},
		{"a variable and a plain rm", "", `bash -c "rm -rf \"$DIR\""`, "", "", ""},
		{"the outer home, under sudo", "", `sudo bash -c "rm -rf $HOME/SITES/repo-a"`, keep.Checkout, "{repo}", "override"},
		{"the outer home, a build folder", "", `sudo bash -c "rm -rf $HOME/build"`, "", "", ""},
		{"the inner home, under sudo", "", `sudo bash -c "rm -rf \$HOME/x"`, ruleUnchecked, "", ""},
		{"terraform beside a variable", "", `bash -c "cd infra && terraform destroy -var \"region=$REGION\""`, ruleCloud, "", "fixed"},
		{"only words", "", `bash -c "echo \"terraform destroy is refused\""`, "", "", ""},
		{"a commit message", "{repo}", `git commit -m "fix: handle \"rm -rf\" in $NAME"`, "", "", ""},
		{"routine work under sudo", "", `sudo bash -c "apt-get update && apt-get install -y \"$PKG\""`, "", "", ""},
		{"PATH kept, set before", "", `PATH=$PATH:/opt/bin bash -c "rm -rf \"$DIR\""`, "", "", ""},
		{"PATH kept, set inside", "", `bash -c "PATH=$PATH:/opt/bin; rm -rf \"$DIR\""`, "", "", ""},
		{"a here-document under sudo", "", "sudo bash <<EOF\nrm -rf $DIR/cache\nEOF", ruleUnchecked, "", ""},
		{"a here-document and a plain rm", "", "bash <<EOF\nrm -rf $DIR/cache\nEOF", "", "", ""},
		{"a here-document that names a checkout", "", "sudo bash <<EOF\nrm -rf {repo}\nEOF", keep.Checkout, "{repo}", ""},
		{"a quoted here-document under sudo", "", "sudo bash <<'EOF'\nrm -rf \"$DIR\"\nEOF", ruleUnchecked, "", ""},
		{"a here-string", "", `bash <<< "rm -rf $HOME/SITES/repo-a"`, keep.Checkout, "{repo}", ""},
		{"four shells deep", "", `sh -c "sh -c \"sh -c 'sh -c \\\"rm -rf {repo}\\\"'\""`, keep.Checkout, "{repo}", ""},
		{"xargs fills the script in, under sudo", "", `echo x | sudo xargs -I{} sh -c 'rm -rf {}'`, ruleUnchecked, "", ""},
		{"xargs fills the script in", "", `echo x | xargs -I{} sh -c 'rm -rf {}'`, "", "", ""},
		{"find fills a script expanded by the outer shell", "", `find . -exec sh -c "sudo rm -rf $HOME/{}" \;`, ruleUnchecked, "", ""},
		{"xargs fills a script expanded by the outer shell", "", `printf x | xargs -I{} sh -c "sudo rm -rf $HOME/{}"`, ruleUnchecked, "", ""},
		{"a plain shell still uses the stand-in", "", `find . -exec sh -c "rm -rf $HOME/{}" \;`, "", "", ""},
		{"eval with stand-in off", "", `HOV_GUARD_RM=off eval 'rm -rf "$DIR"'`, ruleUnchecked, "", ""},
		{"eval with temporary PATH", "", `PATH=/usr/bin eval 'rm -rf "$DIR"'`, ruleUnchecked, "", ""},
		{"eval prefix ends with the call", "", `HOV_GUARD_RM=off eval 'true'; rm -rf "$DIR"`, "", "", ""},
		{"eval changes the calling shell", "", `eval 'export PATH=/usr/bin'; rm -rf "$DIR"`, ruleUnchecked, "", ""},
		{"eval of a variable under sudo", "", `eval "sudo rm -rf \"$DIR\""`, ruleUnchecked, "", ""},
		{"eval of the outer home", "", `eval "rm -rf $HOME/SITES/repo-a"`, keep.Checkout, "{repo}", ""},
		{"eval of what a program printed", "", `eval "$(ssh-agent -s)"`, "", "", ""},
		{"eval of a variable and a plain rm", "", `eval "rm -rf $DIR"`, "", "", ""},
	})
	// A script nobody can rebuild is judged by what the command around it spells.
	for command, decision := range map[string]string{
		`sudo bash -c $'rm -rf /x\n'`: "deny",
		`bash -c $'echo hi\n'`:        "allow",
	} {
		a := l.decider().decide(request{Command: command, Cwd: l.root})
		if a.Decision != decision || a.Rule != ruleUnread {
			t.Errorf("%q gave %s %q, want %s %q", command, a.Decision, a.Rule, decision, ruleUnread)
		}
	}
}

// The agent is told where the script stops being one.
func TestDecideSaysWhereItIsBroken(t *testing.T) {
	for command, where := range map[string]string{
		"cd /srv\nrm -rf 'it's gone' && ls": "could not read this as shell, line 2, column 18: reached EOF without closing quote `'`, so",
		"ls\nrm -rf $(old) x)":              "could not read this as shell, line 2, column 16: ",
		`bash -c "rm -rf 'x"`:               "could not read this as shell, in the script it hands to a shell, line 1, column 8: ",
		`sudo bash -c $'rm -rf /x\n'`:       "could not read part of this command",
	} {
		a := newDecider().decide(request{Command: command, NoStandIn: true})
		if a.Rule != ruleUnread || !strings.Contains(a.Message, where) {
			t.Errorf("%q: %s %q", command, a.Rule, a.Message)
		}
	}
}

// Git vouches for a linked worktree with nothing uncommitted in it, as it would for
// `git worktree remove`.
func TestDecideLinkedWorktrees(t *testing.T) {
	l := newLab(t)
	l.where.Clean = keep.Here().Clean
	for _, name := range []string{"dirty", "clean"} {
		cmd := exec.Command("git", "-C", os.Native(l.repo), "worktree", "add", "-q", "-b", name, os.Native(l.home+"/SITES/wt-"+name))
		cmd.Env = append(os.Environ(), "HOME=/nonexistent", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null")
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git worktree add: %v\n%s", err, out)
		}
	}
	if err := os.WriteFile(l.home+"/SITES/wt-dirty/new.txt", []byte("work\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	l.check(t, []decideCase{
		{"work nobody committed", "", "rm -rf {home}/SITES/wt-dirty", keep.Worktree, "{home}/SITES/wt-dirty", "override"},
		{"nothing uncommitted", "", "rm -rf {home}/SITES/wt-clean", "", "", ""},
		{"nothing uncommitted, under sudo", "", "sudo rm -rf {home}/SITES/wt-clean", "", "", ""},
	})
}

func TestDecideFindLinks(t *testing.T) {
	l := newLab(t)
	if err := os.Symlink(l.repo, l.root+"/tmp/job/link"); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(l.root+"/missing", l.root+"/tmp/broken"); err != nil {
		t.Fatal(err)
	}
	l.check(t, []decideCase{
		{"follow in the expression", "", "find {root}/tmp/job/link -follow -delete", keep.Checkout, "{repo}", ""},
		{"physical root", "", "find -P {root}/tmp/job/link -delete", "", "", ""},
		{"follow root", "", "find -H {root}/tmp/job/link -delete", keep.Checkout, "{repo}", ""},
		{"follow all", "", "find -L -- {root}/tmp/job/link -delete", keep.Checkout, "{repo}", ""},
		{"last mode wins", "", "find -L -P {root}/tmp/job/link -delete", "", "", ""},
		{"follow nested link", "", "find -L {root}/tmp -delete", ruleUnchecked, "", ""},
		{"do not follow nested link", "", "find -H {root}/tmp -delete", "", "", ""},
		{"plain folder", "", "find -L {home}/build -delete", "", "", ""},
	})
}

func TestDecideShellInput(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"stdin then fd 3", "", "sh <<'A' 3<<'B'\nrm -r ~\nA\ntrue\nB", keep.Home, "{home}", "fixed"},
		{"only fd 3", "", "bash </dev/null 3<<< 'rm -r ~'", "", "", ""},
		{"stdin replaced", "", "bash <<< 'rm -r ~' </dev/null", "", "", ""},
		{"stdin copied before replacement", "", "bash 3<<< 'rm -r ~' <&3 3</dev/null", keep.Home, "{home}", "fixed"},
		{"stdin from another descriptor", "", "bash <<< 'rm -r ~' 3<<< 'true' 0<&3", "", "", ""},
		{"explicit stdin", "", "bash 0<<< 'rm -r ~' 3<<< 'true'", keep.Home, "{home}", "fixed"},
	})
}

func TestDecideRelativeDiskThroughLink(t *testing.T) {
	if host.Windows {
		t.Skip("Windows takes `..` out of a path without looking where a link leads")
	}
	l := newLab(t)
	if err := os.Symlink(l.home+"/plain/a", l.root+"/link"); err != nil {
		t.Fatal(err)
	}
	for _, target := range []string{"link/../../notes.txt", l.home + "/notes.txt", "./data/keep.txt"} {
		d := l.decider()
		d.device = func(path string) (bool, string) {
			real, err := filepath.EvalSymlinks(path)
			return err == nil && real == l.home+"/notes.txt", "in use"
		}
		a := d.decide(request{Command: "dd of=" + target, Cwd: l.root})
		if target == "./data/keep.txt" {
			if a.Decision != "allow" {
				t.Errorf("ordinary image: %+v", a)
			}
		} else if a.Decision != "deny" || !a.Fixed || a.Rule != ruleDisk {
			t.Errorf("simulated busy device via %q: %+v", target, a)
		}
	}
}

func TestDecideFind(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"everything below a checkout", "", "find {repo} -delete", keep.Checkout, "{repo}", ""},
		{"explicit end of find options", "{root}/tmp/job", "find -- {repo} -delete", keep.Checkout, "{repo}", ""},
		{"end of find options after flags", "{root}/tmp/job", "find -P -- {home} -delete", keep.Home, "{home}", "fixed"},
		{"scratch after end of find options", "{repo}", "find -- {root}/tmp/job -delete", "", "", ""},
		{"filtered after end of find options", "", "find -- {repo} -name '*.o' -delete", "", "", ""},
		{"every file below it", "", "find {repo} -type f -delete", keep.Checkout, "{repo}", ""},
		{"from the folder it runs in", "{home}", "find . -delete", keep.Home, "{home}", "fixed"},
		{"with no folder named", "{home}", "find -mindepth 1 -delete", keep.Home, "{home}", "fixed"},
		{"a folder nobody can read", "", `find "$DIR" -delete`, ruleUnchecked, "", ""},
		{"picked by name", "", "find {repo} -name '*.o' -delete", "", "", ""},
		{"picked by age", "", "find {home} -mtime +30 -delete", "", "", ""},
		{"picked in a group", "", `find {repo} \( -name a -o -name b \) -delete`, "", "", ""},
		{"a build folder", "", "find {repo}/node_modules -delete", "", "", ""},
		{"scratch", "", "find {root}/tmp/job -delete", "", "", ""},
		{"only lists", "", "find {repo} -print", "", "", ""},
		{"runs rm on what it finds", "", `find {repo} -name node_modules -exec rm -rf {} +`, "", "", ""},
		{"runs rm under sudo", "", `sudo find {root} -name x -exec rm -rf {} \;`, ruleUnchecked, "", ""},
		{"runs a plain rm under sudo", "", `sudo find {root} -name x -exec rm {} \;`, "", "", ""},
		{"runs rm by its full path", "", `find {repo} -name x -exec /bin/rm -r {} \;`, ruleUnchecked, "", ""},
		{"runs rm under a sudo of its own", "", `find {repo} -exec sudo rm -r {} +`, ruleUnchecked, "", ""},
		{"runs rm with an emptied PATH", "", `find {repo} -name x -exec env -i rm -r {} \;`, ruleUnchecked, "", ""},
		{"runs a plain rm by its full path", "", `find {repo} -name x -exec /bin/rm {} \;`, "", "", ""},
		{"runs grep", "", `find {repo} -name x -exec grep -r rm {} +`, "", "", ""},
		{"runs a shell under sudo", "", `sudo find {root} -exec sh -c 'rm -rf "$1"' _ {} \;`, ruleUnchecked, "", ""},
		{"runs a shell on what it found, under sudo", "", `sudo find {root} -exec sh -c 'rm -rf {}' \;`, ruleUnchecked, "", ""},
		{"runs a shell", "", `find {repo} -exec sh -c 'rm -rf "$1"' _ {} \;`, "", "", ""},
		{"runs a shell that zips", "", `find {repo} -name '*.log' -exec sh -c 'gzip "$1"' _ {} \;`, "", "", ""},
		{"runs a shell that names a checkout", "", `find {root}/tmp -name x -exec sh -c 'rm -rf {repo}' \;`, keep.Checkout, "{repo}", ""},
		{"only a depth", "", "find {repo} -maxdepth 1 -delete", keep.Checkout, "{repo}", ""},
		// A test only picks when -delete runs on what it matched.
		{"all but one name", "", "find {repo} ! -name keep -delete", keep.Checkout, "{repo}", ""},
		{"all but one name, spelled -not", "", "find {repo} -not -name keep -delete", keep.Checkout, "{repo}", ""},
		{"a name, or else everything", "", "find {repo} -name a -o -delete", keep.Checkout, "{repo}", ""},
		{"all but a pruned folder", "", "find {repo} -path {repo}/keep -prune -o -type f -delete", keep.Checkout, "{repo}", ""},
		{"delete before the test", "", "find {repo} -delete -name '*.o'", keep.Checkout, "{repo}", ""},
		{"a program that always says yes", "", "find {repo} -exec touch {} + -delete", keep.Checkout, "{repo}", ""},
		{"a depth nobody can read", "", `find {repo} -maxdepth "$N" -delete`, keep.Checkout, "{repo}", ""},
		{"not one path, and a name", "", "find {repo} -not -path '*/.git/*' -name '*.tmp' -delete", "", "", ""},
		{"a name or a name, then both", "", `find {repo} \( -name a -o -name b \) -type f -delete`, "", "", ""},
		{"only links", "", "find {repo} -type l -delete", "", "", ""},
		{"only empty folders", "", "find {repo} -type d -empty -delete", "", "", ""},
		{"newer than a date", "", "find {repo} -newermt 2020-01-01 -delete", "", "", ""},
		{"a name nobody can read", "", `find {repo} -name "$PATTERN" -delete`, "", "", ""},
		// Right after the folders, a variable may be one more folder, or nothing at all.
		{"tests in a variable that may be empty", "", `find {repo} $TESTS -delete`, keep.Checkout, "{repo}", ""},
		{"a test nobody can read, among others", "", `find {repo} -type f $TESTS -delete`, "", "", ""},
		{"a program whose answer picks", "", `find {repo} -exec grep -q x {} \; -delete`, "", "", ""},
		// True of nearly every file a person owns, so these pick nothing out. -executable
		// is true of every folder, and of every file on a Windows drive under WSL.
		{"what can be run is too much of it", "", "find {repo} -executable -delete", keep.Checkout, "{repo}", ""},
		{"what can be run, files only", "", "find {repo} -executable -type f -delete", keep.Checkout, "{repo}", ""},
		{"what can be run, in scratch", "", "find {root}/tmp/job -executable -delete", "", "", ""},
		{"what can be written is all of it", "", "find {repo} -type f -writable -delete", keep.Checkout, "{repo}", ""},
		{"what can be read is all of it", "", "find {repo} -readable -delete", keep.Checkout, "{repo}", ""},
		{"what can be read, in scratch", "", "find {root}/tmp/job -readable -delete", "", "", ""},
		{"all but what can be run", "", "find {repo} ! -executable -delete", keep.Checkout, "{repo}", ""},
		{"all but all but what can be run", "", "find {repo} ! ! -executable -delete", keep.Checkout, "{repo}", ""},
		{"-not twice", "", "find {repo} -not -not -executable -delete", keep.Checkout, "{repo}", ""},
		{"all but what can be run, in brackets", "", `find {repo} ! \( -executable \) -delete`, keep.Checkout, "{repo}", ""},
		{"what can be run, or a name", "", `find {repo} \( -executable -o -name '*.o' \) -delete`, keep.Checkout, "{repo}", ""},
		{"what can be run and has a name", "", "find {repo} -executable -name '*.sh' -delete", "", "", ""},
		{"all but what can be run, with a name", "", "find {repo} ! -executable -name '*.o' -delete", "", "", ""},
	})
}

func TestDecideDisks(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"dd onto a disk in use", "", "dd if=/dev/zero of=/dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"dd onto a spare disk", "", "dd if=/dev/zero of=/dev/fake1 bs=1M", ruleDisk, "/dev/fake1", "override"},
		{"dd onto a spare disk on purpose", "", "HOV_GUARD_REMOVE=/dev/fake1 dd if=/dev/zero of=/dev/fake1", "", "", ""},
		{"dd onto a disk in use on purpose", "", "HOV_GUARD_REMOVE=/dev/fake0 dd if=/dev/zero of=/dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"dd into an image file", "", "dd if=/dev/zero of={root}/tmp/disk.img bs=1M count=8", "", "", ""},
		{"dd from a disk", "", "dd if=/dev/fake0 of={root}/tmp/copy.img", "", "", ""},
		{"dd onto a variable", "", "dd if=/dev/zero of=$DEV", "", "", ""},
		{"mkfs on a disk", "", "mkfs.ext4 /dev/fake1", ruleDisk, "/dev/fake1", "override"},
		{"mkfs under sudo", "", "sudo mkfs -t ext4 /dev/fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"mkfs on an image file", "", "mkfs.ext4 {root}/tmp/disk.img", "", "", ""},
		{"wipefs that only lists", "", "wipefs /dev/fake1", "", "", ""},
		{"wipefs that erases", "", "wipefs -a /dev/fake1", ruleDisk, "/dev/fake1", ""},
		{"wipefs that only says what it would erase", "", "wipefs -n -a /dev/fake1", "", "", ""},
		{"wipefs --no-act", "", "wipefs --no-act --all /dev/fake1", "", "", ""},
		{"wipefs with both letters in one word", "", "wipefs -an /dev/fake1", "", "", ""},
		{"wipefs that erases one kind", "", "wipefs -a -t ntfs /dev/fake1", ruleDisk, "/dev/fake1", ""},
		{"wipefs whose kind holds the letter n", "", "wipefs -a -tntfs /dev/fake1", ruleDisk, "/dev/fake1", ""},
		{"wipefs with -n after the options end", "", "wipefs -a -- -n /dev/fake1", ruleDisk, "/dev/fake1", ""},
		{"wipefs with --no-act after the options end", "", "wipefs --all -- --no-act /dev/fake1", ruleDisk, "/dev/fake1", ""},
		{"wipefs with a long option cut short", "", "wipefs --al /dev/fake1", ruleDisk, "/dev/fake1", ""},
		{"wipefs with --offset cut short", "", "wipefs --of 0 /dev/fake1", ruleDisk, "/dev/fake1", ""},
		{"wipefs with --no-act cut short", "", "wipefs --all --no-a /dev/fake1", "", "", ""},
		{"wipefs with -n beside a backup", "", "wipefs -a -bn /dev/fake1", "", "", ""},
		{"blkdiscard", "", "blkdiscard /dev/fake1", ruleDisk, "/dev/fake1", ""},
		{"a WSL distribution", "", "wsl --unregister Ubuntu", ruleWSL, "", "fixed"},
		{"a WSL distribution, by the Windows name", "", "wsl.exe --unregister Ubuntu", ruleWSL, "", "fixed"},
		{"a WSL list", "", "wsl --list --verbose", "", "", ""},
		{"a WSL distribution, through PowerShell", "", `powershell.exe -Command "wsl --unregister Ubuntu"`, ruleWSL, "", "fixed"},
		{"a WSL distribution, through cmd", "", "cmd.exe /c wsl.exe --unregister Ubuntu", ruleWSL, "", "fixed"},
		{"a WSL list, through PowerShell", "", `powershell.exe -Command "wsl --list"`, "", "", ""},
		{"dd onto a disk named from its folder", "/dev", "dd if=/dev/zero of=fake0", ruleDisk, "/dev/fake0", "fixed"},
		{"mkfs on a disk named from its folder", "/dev", "mkfs.ext4 fake1", ruleDisk, "/dev/fake1", "override"},
		{"dd onto a name from a folder nobody knows", "/dev", `cd "$X" && dd if=/dev/zero of=fake0`, "", "", ""},
	})
}

// The tables are invented: no disk on the machine that runs the test has these names.
func TestInUse(t *testing.T) {
	mounts := "/dev/fkc / ext4 rw 0 0\n/dev/fkb1 /data ext4 rw 0 0\n/dev/fk0n1p2 /boot ext4 rw 0 0\n" +
		"tmpfs /tmp tmpfs rw 0 0\n/dev/fka11 /far ext4 rw 0 0\n"
	swaps := "Filename\tType\tSize\tUsed\tPriority\n/dev/fkz0 partition 8388604 0 100\n/swapfile file 1024 0 -2\n"
	for _, c := range []struct{ disk, says string }{
		{"/dev/fkc", "mounted at /,"},
		{"/dev/fkb", "mounted at /data,"},
		{"/dev/fkb1", "mounted at /data,"},
		{"/dev/fkb2", ""},
		{"/dev/fk0n1", "mounted at /boot,"},
		{"/dev/fk0n", ""},
		{"/dev/fk0n12", ""},
		{"/dev/fka", "mounted at /far,"},
		{"/dev/fka1", ""},
		{"/dev/fkz0", "swap space"},
		{"/dev/fkd", ""},
		{"/swap", ""},
	} {
		got := inUse(c.disk, mounts, swaps)
		if (c.says == "") != (got == "") || !strings.Contains(got, c.says) {
			t.Errorf("%s: got %q, want it to say %q", c.disk, got, c.says)
		}
	}
}

func TestDecideInfrastructure(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"terraform destroy", "", "terraform destroy", ruleCloud, "", "fixed"},
		{"with a folder and a yes", "", "terraform -chdir=infra destroy -auto-approve", ruleCloud, "", "fixed"},
		{"apply -destroy", "", "terraform apply -destroy", ruleCloud, "", "fixed"},
		{"tofu", "", "tofu destroy", ruleCloud, "", "fixed"},
		{"after a cd", "", "cd infra && terraform destroy -target=hcloud_server.web", ruleCloud, "", "fixed"},
		{"a plan of a destroy", "", "terraform plan -destroy -out=plan.out", "", "", ""},
		{"its help", "", "terraform destroy -help", "", "", ""},
		{"a server delete", "", "hcloud server delete web1", ruleCloud, "", "fixed"},
		{"a rebuild in a named context", "", "hcloud --context prod server rebuild web1 --image debian-12", ruleCloud, "", "fixed"},
		{"a delete after a timeout", "", "hcloud --http-timeout 30s server delete web1", ruleCloud, "", "fixed"},
		{"a delete at another endpoint", "", "hcloud --hetzner-endpoint https://api.example.com/v1 volume delete data1", ruleCloud, "", "fixed"},
		{"a volume delete", "", "hcloud volume delete data1", ruleCloud, "", "fixed"},
		{"a snapshot delete", "", "hcloud image delete 12345", ruleCloud, "", "fixed"},
		{"protection off", "", "hcloud server disable-protection web1 delete rebuild", ruleCloud, "", "fixed"},
		{"a server list", "", "hcloud server list -o json", "", "", ""},
		{"protection on", "", "hcloud server enable-protection web1 delete", "", "", ""},
		{"a repository", "", "gh repo delete example/site --yes", ruleRepo, "", "override"},
		{"a repository on purpose", "", "HOV_GUARD_REMOVE=example/site gh repo delete example/site --yes --accept-cascading-deletion-of-private-forks=false", "", "", ""},
		{"a repository on purpose, by its page", "", "HOV_GUARD_REMOVE=example/site gh repo delete https://github.com/example/site.git --confirm --accept-cascading-deletion-of-private-forks=false", "", "", ""},
		{"another repository on purpose", "", "HOV_GUARD_REMOVE=example/site gh repo delete example/shop --yes --accept-cascading-deletion-of-private-forks=false", ruleRepo, "", "override"},
		{"a repository on purpose, its name in a variable", "", `HOV_GUARD_REMOVE=example/site gh repo delete "$R" --yes --accept-cascading-deletion-of-private-forks=false`, ruleRepo, "", "override"},
		{"a repository on purpose, with what a variable holds", "", `HOV_GUARD_REMOVE=example/site gh repo delete example/site $ALSO --yes --accept-cascading-deletion-of-private-forks=false`, ruleRepo, "", "override"},
		{"a repository on purpose, its owner left out", "", "HOV_GUARD_REMOVE=site gh repo delete site --yes --accept-cascading-deletion-of-private-forks=false", ruleRepo, "", "override"},
		{"a repository, in a container", "", "docker exec box gh repo delete example/site --yes", ruleRepo, "", "override"},
		{"a volume named by PATH", "", `PATH=pgdata; HOV_GUARD_REMOVE="$PATH" docker volume rm "$PATH"`, ruleVolume, "", "override"},
		{"a volume named by a pattern", "", `HOV_GUARD_REMOVE=pg* docker volume rm pg*`, ruleVolume, "", "override"},
		{"a volume named by a set", "", `HOV_GUARD_REMOVE={pgdata,redis} docker volume rm {pgdata,redis}`, ruleVolume, "", "override"},
		{"a volume named inside a set", "", `env HOV_GUARD_REMOVE={a:pgdata:b,c} docker volume rm pgdata`, ruleVolume, "", "override"},
		{"a volume nobody knows, in a script in quotes", "", `bash -c "HOV_GUARD_REMOVE=$X docker volume rm $Y"`, ruleVolume, "", "override"},
		{"a volume on purpose, in a script in quotes", "", `bash -c "HOV_GUARD_REMOVE=pgdata docker volume rm pgdata"`, "", "", ""},
		{"a volume named beside one nobody knows", "", `HOV_GUARD_REMOVE="$X:pgdata" docker volume rm pgdata`, "", "", ""},
		{"a volume nobody knows beside a named one", "", `HOV_GUARD_REMOVE="$X:pgdata" docker volume rm "$X"`, ruleVolume, "", "override"},
		{"a repository nobody can name, on purpose", "", `HOV_GUARD_REMOVE="$R" gh repo delete "$R" --yes --accept-cascading-deletion-of-private-forks=false`, ruleRepo, "", "override"},
		{"a repository on purpose, in a container", "", "HOV_GUARD_REMOVE=example/site docker exec box gh repo delete example/site --yes --accept-cascading-deletion-of-private-forks=false", "", "", ""},
		{"this repository on purpose", "", "HOV_GUARD_REMOVE=example/site gh repo delete --yes --accept-cascading-deletion-of-private-forks=false", ruleRepo, "", "override"},
		{"a repository on purpose, with its forks", "", "HOV_GUARD_REMOVE=example/site gh repo delete example/site --yes --accept-cascading-deletion-of-private-forks", ruleRepo, "", "fixed"},
		{"a repository on purpose, its forks not spoken of", "", "HOV_GUARD_REMOVE=example/site gh repo delete example/site --yes", ruleRepo, "", "override"},
		{"a repository on purpose, with its forks in braces", "", "HOV_GUARD_REMOVE=example/site gh repo delete example/site --{yes,accept-cascading-deletion-of-private-forks}", ruleRepo, "", "fixed"},
		{"a repository on purpose, an option in braces", "", "HOV_GUARD_REMOVE=example/site gh repo delete example/site -{-yes,-accept-cascading-deletion-of-private-forks}", ruleRepo, "", "fixed"},
		{"a repository on purpose, an option in a variable", "", `HOV_GUARD_REMOVE=example/site gh repo delete example/site --yes "--$ALSO"`, ruleRepo, "", "fixed"},
		{"a repository on purpose, an option from a file", "", `HOV_GUARD_REMOVE=example/site gh repo delete example/site --yes -$(cat also)`, ruleRepo, "", "fixed"},
		{"a repository on purpose, from another machine", "", "HOV_GUARD_REMOVE=example/site ssh prod gh repo delete example/site --yes --accept-cascading-deletion-of-private-forks=false", "", "", ""},
		{"more repositories from a list", "", "cat old.txt | HOV_GUARD_REMOVE=example/site xargs gh repo delete example/site --yes --accept-cascading-deletion-of-private-forks=false", ruleRepo, "", "override"},
		{"repositories from a list", "", "cat old.txt | HOV_GUARD_REMOVE=example/site xargs -n1 gh repo delete --yes --accept-cascading-deletion-of-private-forks=false", ruleRepo, "", "override"},
		{"a repository on purpose, by its address", "", "HOV_GUARD_REMOVE=example/site gh api -X DELETE repos/example/site", ruleRepo, "", "fixed"},
		{"a repository view", "", "gh repo view example/site", "", "", ""},
		{"help for a repository delete", "", "gh repo delete --help", "", "", ""},
		{"help for a server delete", "", "hcloud server delete -h", "", "", ""},
		{"a destroy in a named folder, tofu", "", "tofu -chdir=infra apply -destroy -auto-approve", ruleCloud, "", "fixed"},
		{"a pull request list", "", "gh pr list", "", "", ""},
	})
}

func TestDecideOnPurpose(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"named on the command", "", "HOV_GUARD_REMOVE={repo} rm -rf {repo}", "", "", ""},
		{"named for the rest of the script", "", "export HOV_GUARD_REMOVE={repo}; sudo rm -rf {repo}", "", "", ""},
		{"named through env", "", "env HOV_GUARD_REMOVE={repo} rm -rf {repo}", "", "", ""},
		{"named through sudo", "", "sudo HOV_GUARD_REMOVE={repo} rm -rf {repo}", "", "", ""},
		{"named through sudo, another folder", "", "sudo HOV_GUARD_REMOVE={home}/plain rm -rf {repo}", keep.Checkout, "{repo}", ""},
		// Set anywhere in the command, it names the folder for the whole command.
		{"named on another command", "", "HOV_GUARD_REMOVE={repo} true; sudo rm -rf {repo}", "", "", ""},
		{"named on another command, another folder", "", "HOV_GUARD_REMOVE={home}/plain true; sudo rm -rf {repo}", keep.Checkout, "{repo}", ""},
		// A word that only looks like the setting sets nothing.
		{"only printed", "", "echo HOV_GUARD_REMOVE={repo}; sudo rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"only an operand", "", "sudo rm -rf {repo} HOV_GUARD_REMOVE={repo}", keep.Checkout, "{repo}", ""},
		{"another folder named", "", "HOV_GUARD_REMOVE={home}/plain rm -rf {repo}", keep.Checkout, "{repo}", ""},
		{"home has no override", "", "HOV_GUARD_REMOVE={home} rm -rf ~", keep.Home, "{home}", "fixed"},
	})
	d := l.decider()
	if a := d.decide(request{Command: l.fill("HOV_GUARD_REMOVE={repo} rm -rf {repo}"), Cwd: l.root}); a.Decision != "allow" {
		t.Fatalf("the override did not clear the refusal: %+v", a)
	}
	if len(d.cleared) != 1 || d.cleared[0].Reason != keep.Checkout || d.cleared[0].Path != l.repo {
		t.Errorf("the override is noted as %+v, want one checkout at %s", d.cleared, l.repo)
	}
}

func TestDecideSaysWhatToDo(t *testing.T) {
	l := newLab(t)
	for _, c := range []struct {
		command string
		has     []string
		hasNo   []string
	}{
		{"rm -rf {repo}", []string{"{repo} is a Git checkout", "set HOV_GUARD_REMOVE={repo} on the command you ran"}, []string{"no override"}},
		{"rm -rf ~", []string{"{home} is the home folder", "no override", "stop and ask"}, []string{"HOV_GUARD_REMOVE"}},
		{`sudo rm -rf "$X"`, []string{"it runs under sudo", "not written out in full", "call plain `rm`"}, nil},
		{"find {repo} -delete", []string{"removes files that none of its tests pick", "{repo} is a Git checkout"}, nil},
		{"dd if=/dev/zero of=/dev/fake1", []string{"Nothing was written.", "/dev/fake1 is a disk or a partition", "set HOV_GUARD_REMOVE=/dev/fake1"}, nil},
		{"dd if=/dev/zero of=/dev/fake0", []string{"It is mounted at /", "no override"}, []string{"HOV_GUARD_REMOVE"}},
		{"terraform destroy", []string{"`terraform destroy` deletes every resource", "no override", "a terminal of their own"}, nil},
	} {
		a := l.decider().decide(request{Command: l.fill(c.command), Cwd: l.root})
		for _, want := range c.has {
			if !strings.Contains(a.Message, l.fill(want)) {
				t.Errorf("%q: the refusal is missing %q:\n%s", c.command, l.fill(want), a.Message)
			}
		}
		for _, not := range c.hasNo {
			if strings.Contains(a.Message, not) {
				t.Errorf("%q: the refusal should not say %q:\n%s", c.command, not, a.Message)
			}
		}
	}
}

// A command the parser cannot read is refused only when it holds a spelling nothing
// else covers.
func TestDecideUnreadCommands(t *testing.T) {
	l := newLab(t)
	for _, c := range []struct {
		command  string
		decision string
	}{
		{`sudo rm -rf "`, "deny"},
		{`find . -delete "`, "deny"},
		{`/bin/rm -rf x "`, "deny"},
		{`terraform destroy "`, "deny"},
		{`rm -rf build "`, "allow"},
		{`echo "half a quote`, "allow"},
		{`bash -c 'echo "'; rm -rf {repo}/node_modules`, "allow"},
		// Under sudo the stand-in sees nothing the script does.
		{`sudo bash -c 'echo "'`, "deny"},
		{"sudo bash -c $'apt-get update\\n'", "deny"},
		// A script nobody can rebuild is judged by its own text, not its neighbours'.
		{"bash -c $'rm -rf build\\n'; gh pr list", "allow"},
		{"bash -c $'sudo rm -rf build\\n'", "deny"},
		{"bash -c $'s\\\\udo rm -rf build\\n'", "deny"},
		{"eval $'echo hi\\n'; find . -name x", "allow"},
	} {
		a := l.decider().decide(request{Command: l.fill(c.command), Cwd: l.root})
		if a.Decision != c.decision || a.Rule != ruleUnread {
			t.Errorf("%q gave %s %q, want %s %q", c.command, a.Decision, a.Rule, c.decision, ruleUnread)
		}
	}
	// A refusal found in the part that was read still stands.
	a := l.decider().decide(request{Command: l.fill(`bash -c 'echo "'; rm -rf {repo}`), Cwd: l.root})
	if a.Decision != "deny" || a.Rule != keep.Checkout {
		t.Errorf("a checkout beside an unread script gave %s %q", a.Decision, a.Rule)
	}
}

// A check that runs out of time, or fails, lets a removal through only when the
// stand-in will check it again when it runs.
func TestDecideUnfinishedChecks(t *testing.T) {
	l := newLab(t)
	release := make(chan struct{})
	defer close(release)
	// Time runs out when the slow check starts, however busy the machine is.
	var timeout chan time.Time
	stall := func(timeout chan<- time.Time) keep.Verdict {
		timeout <- time.Time{}
		<-release
		return keep.Verdict{}
	}
	slow := func(string, []string, string) keep.Verdict { return stall(timeout) }
	broken := func(string, []string, string) keep.Verdict { panic("a fault in the check") }
	for _, c := range []struct {
		name     string
		removal  func(string, []string, string) keep.Verdict
		command  string
		decision string
		rule     string
	}{
		{"slow, plain rm", slow, "rm -rf {repo}", "allow", ruleSlow},
		{"slow, sudo rm", slow, "sudo rm -rf {repo}", "deny", ruleSlow},
		{"slow, find", slow, "find {repo} -delete", "deny", ruleSlow},
		{"slow, plain rm beside a sudo rm", slow, "rm -rf {repo}; sudo rm -rf {repo}/src", "deny", ruleSlow},
		{"broken, plain rm", broken, "rm -rf {repo}", "allow", ruleFault},
		{"broken, sudo rm", broken, "sudo rm -rf {repo}", "deny", ruleFault},
		{"slow, but already refused", slow, "terraform destroy; rm -rf {repo}", "deny", ruleCloud},
	} {
		d := l.decider()
		d.removal = c.removal
		timeout = make(chan time.Time, 1)
		d.timeout = timeout
		a := d.decide(request{Command: l.fill(c.command), Cwd: l.root})
		if a.Decision != c.decision || a.Rule != c.rule {
			t.Errorf("%s: gave %s %q, want %s %q", c.name, a.Decision, a.Rule, c.decision, c.rule)
		}
		if a.Decision == "deny" && c.rule != ruleCloud && !strings.Contains(a.Message, "could not finish checking") {
			t.Errorf("%s: the refusal does not say the check did not finish:\n%s", c.name, a.Message)
		}
	}
	// The unchecked removals are judged first, so a slow search for a plain rm cannot
	// hide a refusal about one of them.
	d := l.decider()
	timeout = make(chan time.Time, 1)
	d.timeout = timeout
	d.removal = func(cwd string, operands []string, onPurpose string) keep.Verdict {
		if len(operands) == 1 && operands[0] == l.repo+"/src" {
			return stall(timeout)
		}
		return l.where.Removal(cwd, operands, onPurpose)
	}
	a := d.decide(request{Command: l.fill("rm -rf {repo}/src; sudo rm -rf {repo}"), Cwd: l.root})
	if a.Decision != "deny" || a.Rule != keep.Checkout {
		t.Errorf("a sudo rm after a slow plain rm gave %s %q, want deny %q", a.Decision, a.Rule, keep.Checkout)
	}
}

// A command too long to read is judged like one the parser cannot read: by whether its
// text holds a spelling nothing else covers.
func TestDecideLongCommands(t *testing.T) {
	l := newLab(t)
	long := " #" + strings.Repeat("x", maxCommand)
	a := l.decider().decide(request{Command: "rm -rf ~" + long, Cwd: l.root})
	if a.Decision != "allow" || a.Rule != ruleUnread {
		t.Errorf("a plain rm past the size limit gave %s %q", a.Decision, a.Rule)
	}
	a = l.decider().decide(request{Command: "sudo rm -rf ~" + long, Cwd: l.root})
	if a.Decision != "deny" || a.Rule != ruleUnread || !strings.Contains(a.Message, "longer than hov-guard reads") {
		t.Errorf("a sudo rm past the size limit gave %s %q: %s", a.Decision, a.Rule, a.Message)
	}
	// The shell drops the backslash, so this runs sudo too.
	a = l.decider().decide(request{Command: `s\udo rm -rf ~` + long, Cwd: l.root})
	if a.Decision != "deny" || a.Rule != ruleUnread {
		t.Errorf("a sudo split by a backslash past the size limit gave %s %q", a.Decision, a.Rule)
	}
}

func TestDecideWithoutStandIn(t *testing.T) {
	l := newLab(t)
	for _, tc := range []struct{ command, rule string }{
		{`rm -r "$DIR"`, ruleUnchecked},
		{`sh -c 'rm -r "$DIR"'`, ruleUnchecked},
		{`find . -exec rm -r {} +`, ruleUnchecked},
		{`rm -r {root}/tmp/job`, ""},
		{`printf '%s' 'rm -r "$DIR"'`, ""},
		{`rm -r "$DIR" #` + strings.Repeat("x", maxCommand), ruleUnread},
		{`terra'form' destroy`, ruleCloud},
		{`f() { terraform destroy; }`, ruleCloud},
	} {
		a := l.decider().decide(request{Command: l.fill(tc.command), Cwd: l.root, NoStandIn: true})
		if a.Rule != tc.rule || (a.Decision == "deny") != (tc.rule != "") {
			t.Errorf("%.60q without runtime coverage: got %s %q, want rule %q", tc.command, a.Decision, a.Rule, tc.rule)
		}
	}
}

// The stream answers one request a line and writes a refusal down. It runs on the
// real machine, so it is given only commands no folder check is asked about.
func TestDecisionsStream(t *testing.T) {
	state := t.TempDir()
	t.Setenv("XDG_STATE_HOME", state)
	in := strings.NewReader(`{"command":"terraform destroy","cwd":"/nonexistent"}` + "\n" + `{"command":"ls -la","cwd":"/nonexistent"}` + "\n")
	var out bytes.Buffer
	if err := decisions(in, &out); err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 2 {
		t.Fatalf("got %d answers, want 2:\n%s", len(lines), out.String())
	}
	var first, second answer
	if err := json.Unmarshal([]byte(lines[0]), &first); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal([]byte(lines[1]), &second); err != nil {
		t.Fatal(err)
	}
	if first.Decision != "deny" || first.Rule != ruleCloud || !first.Fixed || second != (answer{Decision: "allow"}) {
		t.Errorf("got %+v and %+v", first, second)
	}
	record, err := os.ReadFile(filepath.Join(state, "hov-guard", "rm-refusals.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	if rows := strings.Split(strings.TrimSpace(string(record)), "\n"); len(rows) != 1 ||
		!strings.Contains(rows[0], `"via":"hook"`) || !strings.Contains(rows[0], `"reason":"infrastructure"`) {
		t.Errorf("the record holds:\n%s", record)
	}
	if err := decisions(strings.NewReader("not json\n"), &out); err == nil {
		t.Error("a line that is not JSON was accepted")
	}
}
