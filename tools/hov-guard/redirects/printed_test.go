package main

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"os/exec"
	"strings"
	"testing"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// What a refusal prints is pasted as it stands. The line that copies and then deletes
// has to get past this check itself, and must delete nothing unless the copy worked.
func TestPrintedCopyLines(t *testing.T) {
	l := newLab(t)
	// A server keeps each thing as a file. As Docker does, run makes a volume that is not
	// there, and an empty volume still gives an archive with something in it.
	const server = `#!/bin/sh
tool=${0##*/}
echo "$tool $*" >>"$HOME/calls"
for last; do :; done
case "$tool $1 $2" in
*"volume inspect") test -e "$HOME/things/$last" ;;
*"volume rm") test "$HOV_GUARD_REMOVE" = "$last" && rm "$HOME/things/$last" ;;
*" run "*) at=${4%%:*}; test -e "$HOME/things/$at" || : >"$HOME/things/$at"; echo "archive of"; cat "$HOME/things/$at"; test ! -e "$HOME/full" ;;
"pg_dump "*) test -e "$HOME/things/$last" && cat "$HOME/things/$last" && test ! -e "$HOME/full" ;;
"dropdb "*) test "$HOV_GUARD_REMOVE" = "$last" && rm "$HOME/things/$last" ;;
"gh repo clone") test "$6" = --mirror && test ! -e "$HOME/full" && cp "$HOME/things/${3#*/}" "$4" ;;
"gh repo delete") test "$HOV_GUARD_REMOVE" = "$3" && rm "$HOME/things/${3#*/}" ;;
esac
`
	for _, c := range []struct{ typed, deletes string }{
		{"docker volume rm shop", "docker volume rm shop"},
		{"docker volume rm -f shop", "docker volume rm shop"},
		{"sudo docker volume rm shop", "docker volume rm shop"},
		{"docker compose down -v", "docker volume rm shop"},
		{"podman volume prune -f", "podman volume rm shop"},
		{"dropdb shop", "dropdb shop"},
		{"dropdb -h db.example.com -p5433 --username='shop admin' shop", "dropdb -h db.example.com -p 5433 -U shop admin shop"},
		{"gh repo delete acme/shop", "gh repo delete acme/shop --yes " + keep.KeepsForks},
		{"gh repo delete https://github.com/acme/shop --yes", "gh repo delete acme/shop --yes " + keep.KeepsForks},
		{"gh repo delete shop --yes", "gh repo delete acme/shop --yes " + keep.KeepsForks},
		{"gh repo delete --yes", "gh repo delete acme/shop --yes " + keep.KeepsForks},
		{"for r in shop till; do gh repo delete acme/$r --yes; done", "gh repo delete acme/shop --yes " + keep.KeepsForks},
		{"gh api -X DELETE repos/acme/shop", "gh repo delete acme/shop --yes " + keep.KeepsForks},
		{`curl -X DELETE -H "Authorization: Bearer $GITHUB_TOKEN" https://api.github.com/repos/acme/shop`, "gh repo delete acme/shop --yes " + keep.KeepsForks},
	} {
		said := l.decider().decide(request{Command: c.typed, Cwd: l.root}).Message
		_, line, found := strings.Cut(said, "\nf=~/")
		if !found {
			t.Errorf("%s: no line to copy it first: %q", c.typed, said)
			continue
		}
		line, _, _ = strings.Cut(line, "\n")
		line = strings.ReplaceAll("f=~/"+line, "<name>", "shop")
		line = strings.ReplaceAll(line, "<owner>", "acme")
		if a := l.decider().decide(request{Command: line, Cwd: l.root}); a.Decision != "allow" {
			t.Errorf("%s: the line it prints is refused: %s\n%s", c.typed, line, a.Message)
		}
		for _, when := range []string{"all is well", "the copy fails", "there is no such thing"} {
			top := filepath.Join(t.TempDir(), "a home")
			run := func(script string) string {
				cmd := exec.Command("sh", "-c", script)
				cmd.Env = []string{"HOME=" + top, "PATH=" + top + ":/usr/bin:/bin"}
				out, err := cmd.CombinedOutput()
				if err != nil {
					return "failed " + string(out)
				}
				return string(out)
			}
			if err := os.MkdirAll(filepath.Join(top, "things"), 0o755); err != nil {
				t.Fatal(err)
			}
			for _, tool := range []string{"docker", "podman", "dropdb", "pg_dump", "gh"} {
				if err := os.WriteFile(filepath.Join(top, tool), []byte(server), 0o755); err != nil {
					t.Fatal(err)
				}
			}
			run("cd; echo rows >things/shop; echo rows >things/other")
			switch when {
			case "the copy fails":
				run("cd; touch full")
			case "there is no such thing":
				run("cd; rm things/shop")
			}
			first := run(line)
			calls := run("cat ~/calls")
			if deleted := strings.Contains(calls, c.deletes+"\n"); deleted != (when == "all is well") || strings.HasPrefix(first, "failed") == deleted {
				t.Errorf("%s, when %s: ran\n%s%s", c.typed, when, calls, first)
			}
			if when != "all is well" {
				continue
			}
			run(line) // within the second, and once it is over
			time.Sleep(1100 * time.Millisecond)
			run(line)
			if saved := run("cat ~/shop-*"); !strings.Contains(saved, "rows") {
				t.Errorf("%s: a second run lost the copy the first one made: %q", c.typed, saved)
			}
		}
	}
	// The line would copy one server and delete on the other.
	for _, typed := range []string{
		"docker --context prod volume rm shop", "docker -H ssh://me@prod.example.com volume rm shop", "DOCKER_HOST=ssh://prod docker volume rm shop",
		"export DOCKER_HOST=ssh://prod; docker compose down -v", "ssh prod docker volume rm shop", "podman --remote --connection prod volume rm shop",
		"docker-compose --context prod down -v", "PGHOST=db.example.com dropdb shop", "dropdb -h $DB_HOST shop", "dropdb --maintenance-db=postgresql://db.example.com/postgres shop",
		"dropdb --hos=db.example.com shop", "ssh prod dropdb shop", "docker exec db dropdb shop", "docker compose exec db dropdb -U me shop",
		"kubectl exec db-0 --context=prod -- dropdb shop", "sudo podman volume rm shop", "sudo -u postgres dropdb shop", "DOCKER_CONFIG=/srv/prod docker volume rm shop",
		"set -a; . ./prod.env; set +a; dropdb shop",
		"GH_HOST=git.example.com gh repo delete acme/shop --yes", "export GH_CONFIG_DIR=/srv/bot; gh repo delete acme/shop --yes", "ssh prod gh repo delete acme/shop --yes",
		"ssh prod xargs gh repo delete acme/shop", "sudo -u deploy xargs -a /tmp/x gh repo delete acme/shop",
		"docker exec box gh repo delete acme/shop --yes",
	} {
		a := l.decider().decide(request{Command: typed, Cwd: l.root})
		if a.Decision != "deny" || strings.Contains(a.Message, "f=~/") || !strings.Contains(a.Message, "Look at what it holds") {
			t.Errorf("%s: %s %q", typed, a.Decision, a.Message)
		}
	}
}

// The line would delete a repository of the same name on github.com.
func TestRepositoryOnAnotherServer(t *testing.T) {
	l := newLab(t)
	for _, typed := range []string{
		"gh api --hostname git.example.com -X DELETE repos/acme/shop", "gh api -X DELETE https://git.example.com/api/v3/repos/acme/shop",
		"gh api -X DELETE https://$HOST/api/v3/repos/acme/shop", "GH_HOST=git.example.com gh api -X DELETE repos/acme/shop",
		"ssh prod gh api -X DELETE repos/acme/shop", "sudo -u deploy curl -X DELETE https://api.github.com/repos/acme/shop",
	} {
		if a := l.decider().decide(request{Command: typed, Cwd: l.root}); a.Decision != "deny" || !a.Fixed || strings.Contains(a.Message, "gh repo delete") || strings.Contains(a.Message, keep.Named) {
			t.Errorf("%s: %s %q", typed, a.Decision, a.Message)
		}
	}
}

// Git is asked about a checkout once its removal is refused. However slow it is, and
// whatever it leaves running, the refusal stands.
func TestSlowGitKeepsTheRefusal(t *testing.T) {
	l := newLab(t)
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "git"), []byte("#!/bin/sh\nsleep 20 &\nsleep 20\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	began := time.Now()
	a := l.decider().decide(request{Command: "rm -rf " + l.repo, Cwd: l.root})
	if a.Decision != "deny" || a.Rule != keep.Checkout || time.Since(began) > 2500*time.Millisecond {
		t.Errorf("%s %q after %s", a.Decision, a.Rule, time.Since(began))
	}
}
