package main

import (
	"os"
	"path/filepath"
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
				words = append(words, "remote:a*")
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
