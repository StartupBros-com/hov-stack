package main

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"os/exec"
	"strings"
	"testing"
)

// The program is built, linked under each tool's name, and put ahead of a pretend tool
// that only writes down how it was called.
func TestCloudToolsStartedByAScript(t *testing.T) {
	if host.Windows {
		t.Skip("tests/git-bash.sh does this there")
	}
	root, err := filepath.EvalSymlinks(t.TempDir()) // a link on macOS, and refusals name the real place
	if err != nil {
		t.Fatal(err)
	}
	path := func(name string) string { return filepath.Join(root, name) }
	put := func(name, text string) {
		t.Helper()
		if err := os.MkdirAll(filepath.Dir(path(name)), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path(name), []byte(text), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if out, err := exec.Command("go", "build", "-o", path("decide"), ".").CombinedOutput(); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	for tool := range cloudTools {
		put("real/"+tool, "#!/bin/sh\nfor a; do printf '[%s]' \"$a\"; done >> \""+path("reached")+"\"\nexit 7\n")
		if err := os.MkdirAll(path("front"), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(path("decide"), path("front/"+tool)); err != nil {
			t.Fatal(err)
		}
	}
	savePlan(t, path("grows"), planOf(change{"hcloud_server.web", actUpdate}))
	savePlan(t, path("kills"), planOf(change{"hcloud_server.web", actReplace}))
	savePlan(t, path("dns"), planOf(change{"cloudflare_record.www", actDelete}))

	run := func(script string) (code int, said, reached string) {
		os.Remove(path("reached"))
		put("inner.sh", script+"\n")
		put("outer.sh", ". ./inner.sh\n")
		cmd := exec.Command("sh", "outer.sh")
		cmd.Dir = root
		cmd.Env = []string{"PATH=" + path("front") + ":" + path("real") + ":/usr/bin:/bin", "HOME=" + path("home"), "XDG_STATE_HOME=" + path("state")}
		out, _ := cmd.CombinedOutput()
		seen, _ := os.ReadFile(path("reached"))
		return cmd.ProcessState.ExitCode(), string(out), string(seen)
	}
	for script, why := range map[string]string{
		"hcloud server delete web":                                     "deletes a cloud server",
		"NAME='a web'; hcloud --context prod server delete \"$NAME\"":  "deletes a cloud server",
		"gcloud compute instances delete web-1 web-2 --quiet":          "deletes a server",
		"doctl compute droplet delete --tag-name web --force":          "deletes a server",
		"terraform destroy -auto-approve":                              "deletes every resource",
		"kubectl delete namespace shop":                                "deletes a namespace",
		"helm uninstall shop":                                          "deletes a release",
		"aws rds delete-db-instance --db-instance-identifier app":      "deletes a hosted database",
		"pulumi destroy --yes":                                         "deletes every resource",
		"tofu -chdir=infra apply -destroy":                             "deletes every resource",
		`terraform -chdir="$DIR" destroy -auto-approve`:                "deletes every resource",
		"terraform apply -auto-approve":                                "Save the plan",
		"terraform apply kills":                                        "This plan destroys hcloud_server.web",
		"HOV_GUARD_REMOVE=" + path("kills") + " terraform apply kills": "This plan destroys hcloud_server.web",
		"terraform apply dns":                                          "HOV_GUARD_REMOVE=" + path("dns"),
	} {
		if code, said, reached := run(script); code != 1 || !strings.Contains(said, why) || reached != "" {
			t.Errorf("%s: exit %d, reached %q, said %s", script, code, reached, said)
		}
	}
	for script, want := range map[string]string{
		"hcloud server list":                                       "[server][list]",
		"kubectl delete pod web":                                   "[delete][pod][web]",
		"HOV_GUARD_REMOVE=shop kubectl delete namespace shop":      "[delete][namespace][shop]",
		"az group delete --name pool-1 --yes":                      "[group][delete][--name][pool-1][--yes]",
		"aws ec2 terminate-instances --instance-ids i-1":           "[ec2][terminate-instances][--instance-ids][i-1]",
		"gcloud compute instances delete job-1 --delete-disks all": "[compute][instances][delete][job-1][--delete-disks][all]",
		"hcloud server create --name \"it's a web\" '' ":           "[server][create][--name][it's a web][]",
		"terraform plan -out=grows":                                "[plan][-out=grows]",
		"terraform apply grows":                                    "[apply][grows]",
		"terraform plan -var \"a=$(printf '\\377')\"":              "[plan][-var][a=\xff]",
		"HOV_GUARD_RM=off terraform destroy":                       "[destroy]",
		"HOV_GUARD_REMOVE=" + path("dns") + " terraform apply dns": "[apply][dns]",
	} {
		if code, said, reached := run(script); code != 7 || reached != want || said != "" {
			t.Errorf("%s: exit %d, reached %q, said %s", script, code, reached, said)
		}
	}
	record, _ := os.ReadFile(path("state/hov-guard/rm-refusals.jsonl"))
	if !strings.Contains(string(record), `"via":"hcloud"`) || !strings.Contains(string(record), `"via":"terraform"`) {
		t.Errorf("the record does not say which stand-in refused:\n%s", record)
	}
}

// The installer links the names this program answers to, no more and no fewer.
func TestInstallerLinksTheCloudTools(t *testing.T) {
	if host.Windows {
		t.Skip("tests/git-bash.sh does this there")
	}
	text, err := os.ReadFile("../../../scripts/install-hov-guard-rm.sh")
	if err != nil {
		t.Fatal(err)
	}
	_, list, _ := strings.Cut(string(text), "\nCLOUD_TOOLS=\"")
	list, _, _ = strings.Cut(list, "\"")
	names := strings.Fields(list)
	if len(names) != len(cloudTools) {
		t.Errorf("the installer links %d tools, not %d", len(names), len(cloudTools))
	}
	for _, name := range names {
		if !cloudTools[name] {
			t.Errorf("the installer links %s, which the program does not answer to", name)
		}
	}
}
