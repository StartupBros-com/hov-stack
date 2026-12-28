package main

import (
	"fmt"
	"strings"
	"testing"
	"time"
)

// inOneLab asks about many commands from one empty folder.
func inOneLab(t *testing.T) func(agent, command string) answer {
	l, cwd := newLab(t), t.TempDir()
	return func(agent, command string) answer {
		return l.decider().decide(request{Command: command, Cwd: cwd, Rules: exampleRules, Agent: agent})
	}
}

// What a launcher runs is judged like the same command without it.
func TestDecideBehindLaunchers(t *testing.T) {
	ask := inOneLab(t)
	lost := []string{"aws s3 rb s3://shop --force", "hcloud server delete web", "terraform destroy -auto-approve", "dropdb -h db.example.com shop",
		"psql -h db.example.com -c 'DROP TABLE users'", "kubectl delete namespace prod"}
	fine := []string{"aws s3 ls", "hcloud server list", "terraform plan", "psql -h db.example.com -c 'SELECT 1'", "kubectl get pods", "pytest -k 'find or git'"}
	for _, launcher := range []string{
		"uv run %s", "uv run --with boto3 %s", "uv --directory x run -- %s", "poetry run %s", "bundle exec %s", "mise exec -- %s", "direnv exec . %s",
		"doppler run -- %s", "doppler run --project aws -- %s", "op run --env-file .env -- %s", "dotenvx run -f .env -- %s", "npx dotenv -e .env -- %s",
		"aws-vault exec prod -- %s", "sops exec-env secrets.yaml %q", "flock /tmp/l %s", "flock -w 5 /tmp/l -c %q", "systemd-run --user -p MemoryMax=2G %s",
		"systemd-run --user --unit=x bash -lc %q", "watch -n 5 %s", "watch %q", "script -qc %q /dev/null", "tmux new-session -d -s x %q",
		"tmux send-keys -t x %q Enter", "screen -dmS x bash -c %q", "taskset -c 1 %s", "strace -f %s", "nix develop -c %s", "nix-shell --run %q",
		"concurrently -n a,b 'pnpm dev' %q", "sg docker -c %q", "flock /tmp/l uv run %s", "wrapper --profile prod -- %s",
		"docker exec web sh -c %q", "docker exec -e A=1 web bash -lc %q", "docker compose exec web sh -c %q", "docker run --rm -v /x:/y img sh -c %q",
		"docker run --rm img %s", "docker compose run --rm web %s", "kubectl exec web -- sh -c %q", "bwrap --dev-bind / / %s",
		"cmd.exe /c %s", "docker exec -i web sh <<'E'\n%s\nE",
	} {
		fill := func(command string) string { return fmt.Sprintf(launcher, command) }
		if strings.Contains(launcher, "%q") {
			fill = func(command string) string {
				return strings.ReplaceAll(launcher, "%q", `"`+strings.ReplaceAll(command, `"`, `\"`)+`"`)
			}
		}
		for _, command := range lost {
			if a := ask("claude", fill(command)); a.Decision != "deny" && !(launcher == "cmd.exe /c %s" && strings.HasPrefix(command, "psql")) { // its quotes are gone
				t.Errorf("let through: %s", fill(command))
			}
		}
		for _, command := range fine {
			if a := ask("claude", fill(command)); a.Decision == "deny" {
				t.Errorf("refused: %s\n%s", fill(command), a.Message)
			}
		}
	}
}

func TestDecideLaunchersLeaveAlone(t *testing.T) {
	ask := inOneLab(t)
	for _, command := range []string{
		// The launcher's own work, and words that only look like a program.
		"uv pip uninstall database", "uv tool uninstall terraform", "uv sync", "poetry remove database", "mise install terraform", "mise uninstall terraform@1",
		"bundle install", "op item list", "doppler secrets", "direnv allow .", "tmux kill-session -t db", "tmux send-keys -t x 'please delete the project (now' Enter",
		"nix build", "watch 'ls -la'", "cargo run -- git clean", "go run . -- rm -rf /", "tool --note 'terraform destroy' -- x",
		"docker run --rm img echo dropdb shop", "docker run --rm img echo gh repo delete a/b", "flock /tmp/l echo rm -rf /etc", "watch echo rm -rf /",
		"strace -f printf 'rm -rf /'", "tmux rename-window 'rm -rf /etc is blocked'", "tmux display-message 'rm -rf / was refused'",
		"powershell.exe -c \"Write-Host \\\"next: \\`gh repo delete a/b\\` is refused\\\"\"",
		// Files in a container or a sandbox are not the ones here.
		"docker exec web rm -rf /var/lib/app", "docker exec web sh -c 'rm -rf /etc && echo x > /etc/passwd'", "docker run --rm img sh -c 'cat a > a; rm -rf ~'",
		"docker run --rm -v /x:/y img python3 -c 'import shutil; shutil.rmtree(\"/home\")'", "bwrap --tmpfs /home rm -rf /home", "bwrap --tmpfs /home sh -c 'rm -rf /home'",
		// One with no network reaches nothing.
		"docker run --rm --network none img sh -c 'terraform destroy -auto-approve'", "bwrap --unshare-net --dev-bind / / terraform destroy -auto-approve",
	} {
		if a := ask("claude", command); a.Decision == "deny" {
			t.Errorf("refused: %s\n%s", command, a.Message)
		}
	}
	if a := ask("claude", "bwrap --unshare-all --share-net --dev-bind / / terraform destroy -auto-approve"); a.Decision != "deny" {
		t.Error("a sandbox that shares the network reaches everything")
	}
}

// A delete whose folder is not written out is left to the stand-in, which is not on PATH everywhere.
func TestDecideWhereTheStandInIsNot(t *testing.T) {
	ask := inOneLab(t)
	for command, rule := range map[string]string{
		`bash -c 'rm -rf "$D"'`: "", `flock /tmp/l rm -rf "$D"`: "", `uv run bash -c 'rm -rf "$D"'`: "",
		`bash -lc 'rm -rf "$D"'`: ruleUnchecked, `bash --login -c 'rm -rf "$D"'`: ruleUnchecked, `bash -ic 'rm -rf "$D"'`: ruleUnchecked,
		`systemd-run --user rm -rf "$D"`: ruleUnchecked, `tmux new -d 'rm -rf "$D"'`: ruleUnchecked, `screen -dmS x rm -rf "$D"`: ruleUnchecked,
		`bash -lc 'rm -rf node_modules dist'`: "", `systemd-run --user bash -lc 'cd /tmp && rm -rf dist && pnpm build'`: "",
		`ssh box "bash -lc 'rm -rf \"$D\"'"`: "", `docker exec web bash -lc 'rm -rf "$D"'`: "", `wsl -e bash -lc 'rm -rf "$D"'`: "",
	} {
		if a := ask("claude", command); a.Rule != rule {
			t.Errorf("%s: %q instead of %q", command, a.Rule, rule)
		}
	}
}

func TestDecideLaunchersKeepTheRule(t *testing.T) {
	ask := inOneLab(t)
	for _, launcher := range []string{"docker run --rm img ", "flock /tmp/l ", "systemd-run --user --unit x ", "uv run --with a ", "docker exec web "} {
		if a := ask("claude", launcher+"gh repo delete a/b --yes"); a.Rule != ruleRepo {
			t.Errorf("%s: %q", launcher, a.Rule)
		}
	}
}

// A service, a session, a profile or a lock can have the name of a program.
func TestDecideLaunchersOwnNames(t *testing.T) {
	ask := inOneLab(t)
	for _, command := range []string{
		"docker compose run --rm test dropdb -h db.example.com shop", "docker compose run --rm test sh -c 'gh repo delete a/b --yes'",
		"docker compose run --rm rails sh -c \"psql -h db.example.com -c 'drop database shop'\"", "docker run --rm --name test img sh -c 'terraform destroy'",
		"aws-vault exec test -- terraform destroy", "screen -S test rm -rf /etc", "tmux new -s test -d terraform destroy", "tmux new -s git -d 'rm -rf /etc'",
		"systemd-run --unit test rm -rf /etc", "runuser -u test -- rm -rf /etc", "runuser -u git -- rm -rf /etc", "flock test rm -rf /etc", "flock python terraform destroy",
		"tmux new-sess -d 'rm -rf /etc'", "tmux attach \\; send-keys 'rm -rf /etc' Enter", "tmux rename-window build \\; send-keys 'rm -rf /etc' Enter",
		"tmux -L rename-window new -d 'rm -rf /etc'", "tmux pipe-pane 'rm -rf /etc'", "watch ls ';' 'terraform destroy'",
		"tmux send-keys -t x ls Enter 'terraform destroy' Enter", "tmux new -d -s cat 'rm -rf /etc'", "screen -dmS ag bash -c 'terraform destroy'",
	} {
		if a := ask("claude", command); a.Decision != "deny" {
			t.Errorf("let through: %s", command)
		}
	}
	for _, launcher := range []string{"flock test ", "direnv exec test ", "systemd-run --unit test ", "runuser -u test -- ", "strace -o sort ", "mise exec node -- "} {
		if a := ask("codex", launcher+"acme deploy --prod"); a.Rule != ruleHouse {
			t.Errorf("no house rule behind %q: %+v", launcher, a)
		}
	}
	for _, command := range []string{
		"flock /tmp/l git commit -m 'rm -rf /etc is refused'", "flock /tmp/l git log --grep dropdb shop", "watch -n 5 'git log --oneline'", "tmux -L x display 'rm -rf / was refused'",
		"tmux setb 'rm -rf /etc'", "flock /tmp/l -c 'HOV_GUARD_REMOVE=shop dropdb -h db.example.com shop'", "tmux new -d 'HOV_GUARD_REMOVE=/data/shop rm -rf /data/shop'",
		"tmux new -d -s x \\; rename-window 'rm -rf /etc is refused'", "flock test pnpm test", "docker compose run --rm test pytest -k drop",
	} {
		if a := ask("claude", command); a.Decision == "deny" {
			t.Errorf("refused as %s: %s", a.Rule, command)
		}
	}
}

func TestDecideLaunchersKeepApart(t *testing.T) {
	ask := inOneLab(t)
	for _, command := range []string{
		// What a container's script names on purpose is not named for the rest.
		"docker run --rm img sh -c 'HOV_GUARD_REMOVE=shop true'; dropdb -h db.example.com shop",
		// Files are this machine's again once the container is done.
		"docker exec web sh -c 'rm -rf /etc'; sudo rm -rf /etc", "bwrap --dev-bind / / true; sudo rm -rf /etc",
		"vast-ssh 123 sudo rm -rf -- /etc", "vast-ssh 123 rm -rf -- /home/me/data",
		// A loop is read once more from the folder its first pass ends in.
		"cd /tmp; for i in 1 2; do flock l sudo rm -rf ./*; cd /; done",
	} {
		if a := ask("claude", command); a.Decision != "deny" {
			t.Errorf("let through: %s", command)
		}
	}
	chain := strings.Repeat("watch a -- ", 200) + strings.Repeat("doppler run -x ", 200) + strings.Repeat("flock l ", 200)
	start := time.Now()
	if a := ask("claude", chain+"ls"); a.Decision == "deny" || time.Since(start) > time.Second {
		t.Errorf("a long chain: %q after %s", a.Rule, time.Since(start))
	}
}
