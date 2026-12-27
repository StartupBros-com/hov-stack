package main

import (
	"archive/zip"
	"bytes"
	"encoding/binary"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"slices"
	"strings"
	"testing"
)

// field writes one length-delimited protobuf field.
func field(number int, data []byte) []byte {
	out := binary.AppendUvarint(nil, uint64(number)<<3|2)
	out = binary.AppendUvarint(out, uint64(len(data)))
	return append(out, data...)
}

type change struct {
	address string
	action  byte
}

const (
	actUpdate  = 3
	actDelete  = 5
	actReplace = 6
	actSwap    = 7
	actForget  = 8
)

func planOf(changes ...change) []byte {
	plan := []byte{1<<3 | 0, 3} // version 3
	for _, c := range changes {
		plan = append(plan, field(3, append(field(9, []byte{1<<3 | 0, c.action}), field(13, []byte(c.address))...))...)
	}
	return plan
}

func savePlan(t *testing.T, path string, plan []byte) {
	t.Helper()
	var file bytes.Buffer
	z := zip.NewWriter(&file)
	entry, err := z.Create("tfplan")
	if err == nil {
		_, err = entry.Write(plan)
	}
	if err == nil {
		err = z.Close()
	}
	if err == nil {
		err = os.WriteFile(path, file.Bytes(), 0o644)
	}
	if err != nil {
		t.Fatal(err)
	}
}

// Both files hold the plan `terraform plan -out` (1.17.0) wrote for one invented terraform_data
// resource, without the copies of its state and configuration: its input changed, then its
// triggers_replace.
func TestReadPlansTerraformWrote(t *testing.T) {
	for name, want := range map[string][]string{"update": nil, "replace": {"terraform_data.server"}} {
		gone, ok := readPlan(filepath.Join("testdata", name+".tfplan"))
		if !ok || !slices.Equal(gone, want) {
			t.Errorf("%s: read %v, %q, want %q", name, ok, gone, want)
		}
	}
}

func TestReadPlanRefusesWhatIsNotOne(t *testing.T) {
	good := planOf(change{"hcloud_server.web", actDelete})
	newer := slices.Clone(good)
	newer[1] = 4
	unnamed := append([]byte{1<<3 | 0, 3}, field(3, field(9, []byte{1<<3 | 0, actDelete}))...)
	for name, plan := range map[string][]byte{"cut short": good[:len(good)-3], "another version": newer, "no address": unnamed, "empty": nil} {
		if gone, ok := destroyed(plan); ok {
			t.Errorf("%s: read as a plan that destroys %q", name, gone)
		}
	}
}

func TestKindOf(t *testing.T) {
	for address, want := range map[string]string{
		"hcloud_server.web":    "hcloud_server",
		"hcloud_server.web[0]": "hcloud_server",
		`module.a["x.y"].module.b[2].aws_db_instance.main["k\"].z"]`: "aws_db_instance",
		"module.module.null_resource.module":                         "null_resource",
	} {
		if got := kindOf(address); got != want {
			t.Errorf("%s: %q, want %q", address, got, want)
		}
	}
}

func TestDecideTerraformApply(t *testing.T) {
	l := newLab(t)
	infra := filepath.Join(l.root, "infra")
	if err := os.MkdirAll(infra, 0o755); err != nil {
		t.Fatal(err)
	}
	for name, plan := range map[string][]byte{
		"update":  planOf(change{"hcloud_server.web", actUpdate}, change{"hcloud_volume.data", actForget}),
		"replace": planOf(change{"hcloud_firewall.web", actUpdate}, change{"hcloud_server.web", actReplace}),
		"swap":    planOf(change{`module.db["main"].aws_db_instance.this[0]`, actSwap}),
		"network": planOf(change{"hcloud_server_network.web", actDelete}),
		"search":  planOf(change{"aws_opensearch_domain.logs", actDelete}),
		"login":   planOf(change{"google_service_account.ci", actDelete}),
		"scratch": planOf(change{"terraform_data.a", actReplace}, change{"null_resource.b", actDelete}, change{"random_id.c", actDelete}),
	} {
		savePlan(t, filepath.Join(infra, name), plan)
	}
	if err := os.WriteFile(filepath.Join(infra, "cloud"), []byte(`{"remote_plan_format":1,"run_id":"run-1","hostname":"app.terraform.io"}`), 0o644); err != nil {
		t.Fatal(err)
	}
	l.check(t, []decideCase{
		{"a plan that updates", "{root}/infra", "terraform apply update", "", "", ""},
		{"a plan that replaces a server", "{root}/infra", "terraform apply replace", ruleCloud, "", "fixed"},
		{"the same, past options", "{root}/infra", "terraform apply -parallelism 4 -input=false -auto-approve replace", ruleCloud, "", "fixed"},
		{"new first, then the old one goes", "{root}/infra", "tofu apply swap", ruleCloud, "", "fixed"},
		{"a server cannot be named", "{root}/infra", "HOV_GUARD_REMOVE={root}/infra/replace terraform apply replace", ruleCloud, "", "fixed"},
		{"another folder", "", "terraform -chdir=infra apply replace", ruleCloud, "", "fixed"},
		{"another folder, an update", "", "terraform -chdir=infra apply update", "", "", ""},
		{"after a cd", "", "cd infra && terraform apply {root}/infra/replace", ruleCloud, "", "fixed"},
		{"a link to a network", "{root}/infra", "terraform apply network", ruleCloud, "{root}/infra/network", "override"},
		{"a search domain cannot be named", "{root}/infra", "HOV_GUARD_REMOVE={root}/infra/search terraform apply search", ruleCloud, "", "fixed"},
		{"a login account holds nothing", "{root}/infra", "HOV_GUARD_REMOVE={root}/infra/login terraform apply login", "", "", ""},
		{"that link, named", "{root}/infra", "HOV_GUARD_REMOVE={root}/infra/network terraform apply network", "", "", ""},
		{"nothing outside Terraform", "{root}/infra", "terraform apply scratch", "", "", ""},
		{"no plan", "{root}/infra", "terraform apply -auto-approve", ruleCloud, "", "fixed"},
		{"a yes from a pipe", "{root}/infra", "yes yes | terraform apply", ruleCloud, "", "fixed"},
		{"a value is not a plan", "{root}/infra", "terraform apply -auto-approve -target hcloud_server.web", ruleCloud, "", "fixed"},
		{"a plan that is not there", "{root}/infra", "terraform apply missing", ruleCloud, "", "fixed"},
		{"a plan kept by HCP Terraform", "{root}/infra", "terraform apply cloud", ruleCloud, "", "fixed"},
		{"a plan nobody can name", "{root}/infra", `terraform apply "$PLAN"`, ruleCloud, "", "fixed"},
		{"a plan this command writes", "{root}/infra", "terraform plan -out=update && terraform apply update", ruleCloud, "", "fixed"},
		{"a plan written to a name in a variable", "{root}/infra", `F=update; terraform plan -destroy -out="$F" && terraform apply update`, ruleCloud, "", "fixed"},
		{"a plan another program may write", "{root}/infra", "make plan && terraform apply update", ruleCloud, "", "fixed"},
		{"a script of the project", "{root}/infra", "./plan.sh; terraform apply update", ruleCloud, "", "fixed"},
		{"a program nobody can name", "{root}/infra", "$PLAN_CMD && terraform apply update", ruleCloud, "", "fixed"},
		{"a plan copied over it", "{root}/infra", "cp replace update && terraform apply update", ruleCloud, "", "fixed"},
		{"a plan written by a redirect", "{root}/infra", "cat replace > update; terraform apply update", ruleCloud, "", "fixed"},
		{"a plan written by a block", "{root}/infra", "{ cat replace; } > update; terraform apply update", ruleCloud, "", "fixed"},
		{"a plan whose output is kept", "{root}/infra", `out=$(terraform plan -out=update 2>&1); terraform apply update`, ruleCloud, "", "fixed"},
		{"a make whose output is kept", "{root}/infra", `echo "$(make plan)" && terraform apply update`, ruleCloud, "", "fixed"},
		{"a script read into the shell", "{root}/infra", ". ./plan.sh && terraform apply update", ruleCloud, "", "fixed"},
		{"a plan kept as text first", "{root}/infra", "terraform show update > plan.txt && terraform apply update", "", "", ""},
		{"a look first", "{root}/infra", "terraform plan && terraform apply update", "", "", ""},
		{"a login first", "{root}/infra", `set -a; . ./.env; set +a; export HCLOUD_TOKEN="$(creds get hcloud)"; terraform show update 2>&1 | tail -n 3 && terraform apply update > apply.log 2>&1`, "", "", ""},
		{"on another machine", "{root}/infra", "ssh host 'terraform apply update'", ruleCloud, "", "fixed"},
		{"only what Terraform knows", "{root}/infra", "terraform apply -refresh-only -auto-approve", "", "", ""},
		{"its help", "{root}/infra", "terraform apply -help", "", "", ""},
	})
	a := l.decider().decide(request{Command: "terraform apply -auto-approve", Cwd: infra})
	if !strings.Contains(a.Message, "`terraform plan -out=tfplan`") {
		t.Errorf("the refusal does not say how to go on: %s", a.Message)
	}
	a = l.decider().decide(request{Command: "terraform apply replace", Cwd: infra})
	if !strings.Contains(a.Message, "destroys hcloud_server.web.") {
		t.Errorf("the refusal does not name what would go: %s", a.Message)
	}
}
