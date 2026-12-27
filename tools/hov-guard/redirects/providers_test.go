package main

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"strings"
	"testing"
)

// providerExamples reads the commands the hook's own tests read too.
func providerExamples(t *testing.T) map[string][]string {
	t.Helper()
	text, err := os.ReadFile("testdata/providers.txt")
	if err != nil {
		t.Fatal(err)
	}
	examples, section := map[string][]string{}, ""
	for _, line := range strings.Split(string(text), "\n") {
		if name, ok := strings.CutPrefix(line, "== "); ok {
			section = name
		} else if line != "" && section != "" {
			examples[section] = append(examples[section], line)
		}
	}
	return examples
}

func TestDecideProviders(t *testing.T) {
	l := newLab(t)
	examples := providerExamples(t)
	if len(examples["refused"]) < 100 || len(examples["allowed"]) < 80 {
		t.Fatalf("read %d refused and %d allowed commands", len(examples["refused"]), len(examples["allowed"]))
	}
	for section, commands := range examples {
		for _, command := range commands {
			a := l.decider().decide(request{Command: command, Cwd: l.root})
			if (a.Decision == "deny") != (section == "refused") {
				t.Errorf("%s: %q gave %s\n%s", section, command, a.Decision, a.Message)
			}
			if strings.ContainsRune(a.Message, elsewhere) || strings.Contains(a.Message, dynamic) {
				t.Errorf("%q: a mark of the checker's own is in %q", command, a.Message)
			}
		}
	}
}

// Every command in the table is reached by its first spelling, under every name of the
// tool, and says so in a refusal that names it.
func TestEveryProviderRemoval(t *testing.T) {
	l := newLab(t)
	for _, p := range providerTable {
		for _, name := range strings.Fields(p.names) {
			for _, r := range p.removals {
				words := []string{name}
				for _, word := range strings.Fields(r.words) {
					first, _, _ := strings.Cut(word, "|")
					words = append(words, first)
				}
				said := "`" + strings.Join(words, " ") + "`"
				operand := "remote:a*"
				if r.counts != nil && !r.counts(operand) {
					operand = "gs://a/**"
				}
				words = append(words, operand)
				if r.with != "" {
					words = append(words, strings.Fields(r.with)[0])
				}
				a := l.decider().decide(request{Command: strings.Join(words, " "), Cwd: l.root})
				if a.Decision != "deny" || a.Fixed == (r.named || r.rented) || !strings.Contains(a.Message, said) {
					t.Errorf("%q gave %s, fixed %v\n%s", strings.Join(words, " "), a.Decision, a.Fixed, a.Message)
				}
			}
		}
	}
}

// With no cluster named, the one kubectl is set to decides.
func TestDecideClusterInUse(t *testing.T) {
	l := newLab(t)
	config := filepath.Join(l.root, "kubeconfig")
	t.Setenv("KUBECONFIG", filepath.Join(l.root, "missing")+":"+config)
	use := func(context string) {
		if err := os.WriteFile(config, []byte("apiVersion: v1\ncurrent-context: "+context+"\nkind: Config\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	use("kind-dev")
	l.check(t, []decideCase{
		{"a cluster on this machine", "", "kubectl delete ns staging", "", "", ""},
		{"helm on it", "", "helm uninstall shop", "", "", ""},
		{"another cluster by name", "", "kubectl --context prod delete ns staging", ruleCloud, "", "override"},
		{"another file", "", "kubectl --kubeconfig prod.yaml delete ns staging", ruleCloud, "", "override"},
		{"another server", "", "kubectl --server https://k8s.example.com delete ns staging", ruleCloud, "", "override"},
		{"switched first", "", "kubectl config use-context prod && kubectl delete ns staging", ruleCloud, "", "override"},
		{"another file in the environment", "", "KUBECONFIG=prod.yaml kubectl delete ns staging", ruleCloud, "", "override"},
		{"on another machine", "", "ssh box kubectl delete ns staging", ruleCloud, "", "override"},
	})
	use("prod")
	l.check(t, []decideCase{
		{"a cluster elsewhere", "", "kubectl delete ns staging", ruleCloud, "", "override"},
		{"one on this machine by name", "", "kubectl --context kind-dev delete ns staging", "", "", ""},
	})
	use(`"docker-desktop"`)
	l.check(t, []decideCase{{"a quoted name", "", "kubectl delete ns staging", "", "", ""}})
}

// Copying an empty folder over a place deletes what is stored there. One that a build in
// the same command fills first is another matter.
func TestDecideEmptySource(t *testing.T) {
	l := newLab(t)
	for _, folder := range []string{"empty", "full/of"} {
		if err := os.MkdirAll(filepath.Join(l.root, folder), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	l.check(t, []decideCase{
		{"aws s3 sync ROOT/empty s3://site --delete", "", strings.ReplaceAll("aws s3 sync ROOT/empty s3://site --delete", "ROOT", l.root), ruleCloud, "", "override"},
		{"cd ROOT && aws s3 sync ./empty s3://site/a --delete", "", strings.ReplaceAll("cd ROOT && aws s3 sync ./empty s3://site/a --delete", "ROOT", l.root), ruleCloud, "", "override"},
		{"rclone sync ROOT/empty remote:site", "", strings.ReplaceAll("rclone sync ROOT/empty remote:site", "ROOT", l.root), ruleCloud, "", "override"},
		{"rsync -a --delete ROOT/empty/ web@web-1.example.com:/srv/uploads/", "", strings.ReplaceAll("rsync -a --delete ROOT/empty/ web@web-1.example.com:/srv/uploads/", "ROOT", l.root), ruleCloud, "", "override"},
		{"HOV_GUARD_REMOVE=//site aws s3 sync ROOT/empty s3://site --delete", "", strings.ReplaceAll("HOV_GUARD_REMOVE=//site aws s3 sync ROOT/empty s3://site --delete", "ROOT", l.root), "", "", ""},
		{"aws s3 sync ROOT/empty s3://site", "", strings.ReplaceAll("aws s3 sync ROOT/empty s3://site", "ROOT", l.root), "", "", ""},
		{"aws s3 sync ROOT/empty s3://site --delete --dryrun", "", strings.ReplaceAll("aws s3 sync ROOT/empty s3://site --delete --dryrun", "ROOT", l.root), "", "", ""},
		{"aws s3 sync ROOT/full s3://site --delete", "", strings.ReplaceAll("aws s3 sync ROOT/full s3://site --delete", "ROOT", l.root), "", "", ""},
		{"aws s3 sync ROOT/missing s3://site --delete", "", strings.ReplaceAll("aws s3 sync ROOT/missing s3://site --delete", "ROOT", l.root), "", "", ""},
		{"npm run build && aws s3 sync ROOT/empty s3://site --delete", "", strings.ReplaceAll("npm run build && aws s3 sync ROOT/empty s3://site --delete", "ROOT", l.root), "", "", ""},
		{"rclone copy ROOT/empty remote:site", "", strings.ReplaceAll("rclone copy ROOT/empty remote:site", "ROOT", l.root), "", "", ""},
		{"rsync -a --delete ROOT/empty web@web-1.example.com:/srv/uploads/", "", strings.ReplaceAll("rsync -a --delete ROOT/empty web@web-1.example.com:/srv/uploads/", "ROOT", l.root), "", "", ""},
		{"rsync -a --delete ROOT/full/ web@web-1.example.com:/srv/uploads/", "", strings.ReplaceAll("rsync -a --delete ROOT/full/ web@web-1.example.com:/srv/uploads/", "ROOT", l.root), "", "", ""},
		{"rsync -an --delete ROOT/empty/ web@web-1.example.com:/srv/uploads/", "", strings.ReplaceAll("rsync -an --delete ROOT/empty/ web@web-1.example.com:/srv/uploads/", "ROOT", l.root), "", "", ""},
	})
}
