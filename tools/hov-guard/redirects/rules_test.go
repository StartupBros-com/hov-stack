package main

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"strings"
	"testing"
)

const exampleRules = "../guard-rules.example.json"

func underRules(t *testing.T, agent, command string) answer {
	t.Helper()
	return newLab(t).decider().decide(request{Command: command, Cwd: t.TempDir(), Rules: exampleRules, Agent: agent})
}

func TestRulesFindTheProgramHoweverItIsStarted(t *testing.T) {
	const deploy = "acme deploy --prod"
	for _, command := range []string{
		deploy, "acme --config a.toml deploy web --prod=true", "/usr/local/bin/acme promote x --prod",
		"acme\tdeploy   --prod", `"acme" deploy --prod`, `ac\me dep''loy "--prod"`,
		"cd /tmp && " + deploy, "true; " + deploy + " &", "(" + deploy + ")", "! " + deploy, "coproc " + deploy,
		"# don't stop\n" + deploy + "\n# that's all", "x=$(" + deploy + ")", "echo \"`" + deploy + "`\"",
		"if true; then " + deploy + "; fi", "f() { " + deploy + "; }; f", "for e in a b; do acme deploy $e --prod; done",
		`acme deploy "$APP" --prod`, `echo "a << b"` + "\n" + deploy, "x=$((1 << 2)); " + deploy,
		">out " + deploy, "2>/dev/null " + deploy,
		"bash -c '" + deploy + "'", "bash -ce '" + deploy + "'", "bash -lc '" + deploy + "'", "bash -c -x '" + deploy + "'", "bash -c -- '" + deploy + "'",
		"bash <<< '" + deploy + "'", "bash <<'EOF'\n" + deploy + "\nEOF", "cat <<EOF\n$(" + deploy + ")\nEOF",
		"eval '" + deploy + "'", "eval " + deploy, "env A=1 " + deploy, "sudo -u me " + deploy, "doas " + deploy, "timeout 60 " + deploy,
		"echo web | xargs " + deploy, "flock /tmp/l " + deploy, "flock /tmp/l -c '" + deploy + "'", "watch '" + deploy + "'", "watch -n 5 " + deploy,
		"parallel '" + deploy + "' ::: 1", "script -c '" + deploy + "' /dev/null", "su -c '" + deploy + "' me",
		"find . -name x -exec " + deploy + ` \;`, `find . -exec sh -c '` + deploy + `' \;`,
		"ssh box '" + deploy + "'", "ssh box " + deploy, "mise exec -- " + deploy, "npx " + deploy, "pnpm dlx " + deploy, "strace -f " + deploy,
		"npx --yes acme@latest deploy --prod", "pnpm --filter web exec " + deploy, "yarn workspace web " + deploy,
		"uv run --with a " + deploy, "doppler run -- " + deploy, "op run --env-file .env -- " + deploy,
		deploy + `; echo "half a quote`, // the parser cannot read this one
	} {
		if a := underRules(t, "codex", command); a.Decision != "deny" || a.Rule != ruleHouse || a.Target != "production-deploy" ||
			!strings.Contains(a.Message, "only when I say so") || !strings.Contains(a.Message, "Do not reword it") {
			t.Errorf("%q: %+v", command, a)
		}
	}
}

func TestRulesOnAToolsOwnWords(t *testing.T) {
	// The words of uv itself count for a rule on acme, a container's do not.
	for command, held := range map[string]bool{"uv acme deploy --prod": true, "docker exec web acme deploy --prod": false, "docker run --rm img sh -c 'acme deploy --prod'": false} {
		if a := underRules(t, "codex", command); (a.Rule == ruleHouse) != held {
			t.Errorf("%q: %+v", command, a)
		}
	}
}

func TestRulesLeaveTextAlone(t *testing.T) {
	for _, command := range []string{
		"acme deploy", "acme deploy --prod --dry-run", "acme status --prod", "acme deploy --prod --help", "acme deploy --production",
		"gh pr create --title t --body 'Do not run acme deploy --prod until CI is green'", `git commit -m "acme deploy --prod later"`,
		"ls  # later: acme deploy --prod", "cat > go.sh <<'EOF'\nacme deploy --prod\nEOF", "rg -n 'x|acme deploy --prod' docs",
		"cat scripts/release.sh", "shellcheck scripts/release.sh", "which acme", "echo acme deploy --prod",
		`bash -lc "cat scripts/release.sh"`, "bash -n scripts/release.sh", "find . -name release.sh", "watch 'cat scripts/release.sh'",
		"pnpm exec prettier --check scripts/release.sh", "uv run pytest -k release.sh", "npm view release.sh",
		"acme deploy --note 'not with --prod yet'",
		"gh auth status", "acme settings put --body '{\"public\": false}'", "echo '\"public\": true' > a.json",
	} {
		if a := underRules(t, "codex", command); a.Rule == ruleHouse {
			t.Errorf("%q: %+v", command, a)
		}
	}
}

func TestRulesWithTextAndScripts(t *testing.T) {
	for command, rule := range map[string]string{
		"gh auth token":                                            "print-token",
		"export GH_TOKEN=$(gh auth token)":                         "print-token",
		"gh --hostname a.example auth token":                       "print-token",
		"gh auth status --show-token":                              "print-token",
		"./scripts/release.sh 1.2":                                 "release-script",
		"bash -euo pipefail scripts/release.sh":                    "release-script",
		"find . -name x -exec ./scripts/release.sh {} +":           "release-script",
		`acme -c a.toml settings put --body "{\"public\": true}"`:  "public-setting",
		"bash -x scripts/release.sh":                               "release-script",
		"source scripts/release.sh":                                "release-script",
		"DRY_RUN=0 /opt/app/release.sh --now":                      "release-script",
		"acme settings put --input - <<'J'\n{\"public\": true}\nJ": "public-setting",
		"echo '{\"public\": true}' | acme settings put --input -":  "public-setting",
	} {
		if a := underRules(t, "codex", command); a.Target != rule {
			t.Errorf("%q: want %s, got %+v", command, rule, a)
		}
	}
}

func TestRulesHoldForTheAgentsTheyName(t *testing.T) {
	for agent, held := range map[string]bool{"codex": true, "agy": true, "claude": false, "": false} {
		if a := underRules(t, agent, "acme deploy --prod"); (a.Decision == "deny") != held {
			t.Errorf("deploy by %q: %+v", agent, a)
		}
		if a := underRules(t, agent, "gh auth token"); a.Decision != "deny" {
			t.Errorf("token by %q: %+v", agent, a)
		}
	}
}

func TestRulesFileWithAMistake(t *testing.T) {
	for text, why := range map[string]string{
		`{"rules": [`: "unexpected EOF",
		`{"rules": [{"name": "a", "programs": ["x"]}]}`:                                   "needs a name, a reason",
		`{"rules": [{"name": "a", "reason": "r"}]}`:                                       "at least one program",
		`{"rules": [{"name": "a", "reason": "r", "programs": ["x"], "match": ["("]}]}`:    "missing closing )",
		`{"rules": [{"name": "a", "reason": "r", "programs": ["x"], "unless": "(?=x)"}]}`: "invalid or unsupported Perl syntax",
		`{"rules": [{"name": "a", "reason": "r", "programs": ["x"], "matches": ["x"]}]}`:  "unknown field",
	} {
		file := filepath.Join(t.TempDir(), "guard-rules.json")
		if err := os.WriteFile(file, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
		a := newLab(t).decider().decide(request{Command: "x", Rules: file})
		if a.Decision != "deny" || !strings.Contains(a.Message, why) || !strings.Contains(a.Message, "Repair "+file) {
			t.Errorf("%s: %+v", text, a)
		}
	}
}

// A rule must not cost time that grows faster than the command.
func TestRulesOnALongCommand(t *testing.T) {
	for _, piece := range []string{"acme deploy ", "flock x ", "'", "find . -exec ", "-a b "} {
		underRules(t, "codex", "acme deploy "+strings.Repeat(piece, 30000/len(piece)))
	}
}
