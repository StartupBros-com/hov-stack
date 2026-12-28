package main

import (
	"strings"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// A folder of this system that a container is given is judged like the same folder here.
func TestDecideFoldersGivenToAContainer(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"everything in it", "", `docker run --rm -v "{home}:/h" alpine sh -c 'rm -rf /h/*'`, keep.Home, "{home}", "fixed"},
		{"the home folder by ~", "", `docker run --rm -v ~/SITES:/s alpine rm -rf /s`, keep.Checkouts, "{home}/SITES", "override"},
		{"a checkout by $PWD", "{repo}", `docker run --rm -v "$PWD:/work" -w /work node:22 sh -c 'rm -rf /work'`, keep.Checkout, "{repo}", "override"},
		{"a checkout by $(pwd)", "{repo}", `docker run --rm -v "$(pwd)":/work node:22 rm -rf /work`, keep.Checkout, "{repo}", "override"},
		{"a checkout by a dot", "{repo}", `docker run --rm -v .:/work node:22 rm -rf /work`, keep.Checkout, "{repo}", "override"},
		{"where it starts", "{repo}", `docker run --rm -v .:/work -w /work node:22 sh -c 'rm -rf ./*'`, keep.Checkout, "{repo}", "override"},
		{"by cd", "", `docker run --rm -v {repo}:/work node:22 sh -c 'cd /work && rm -rf *'`, keep.Checkout, "{repo}", "override"},
		{"a folder around it", "", `docker run --rm -v {repo}:/srv/work node:22 rm -rf /srv`, keep.Checkout, "{repo}", "override"},
		{"with no network", "", `docker run --rm --network none -v {repo}:/work node:22 rm -rf /work`, keep.Checkout, "{repo}", "override"},
		{"by --mount", "", `podman run --rm --mount type=bind,source={repo},target=/work node:22 find /work -delete`, keep.Checkout, "{repo}", "override"},
		{"by --entrypoint", "", `docker run --rm --entrypoint sh -v {repo}:/work node:22 -c 'rm -rf /work'`, keep.Checkout, "{repo}", "override"},
		{"of two, the one inside the other", "", `docker run --rm -v {root}/tmp/job:/a -v {repo}:/a/b node:22 rm -rf /a/b`, keep.Checkout, "{repo}", "override"},
		{"on purpose", "", `HOV_GUARD_REMOVE={repo} docker run --rm -v {repo}:/work node:22 rm -rf /work`, "", "", ""},
		{"read only", "", `docker run --rm -v {repo}:/work:ro node:22 rm -rf /work`, "", "", ""},
		{"read only by --mount", "", `docker run --rm --mount type=bind,src={repo},dst=/work,readonly node:22 rm -rf /work`, "", "", ""},
		{"a build in it", "{repo}", `docker run --rm -v "$PWD:/work" -w /work node:22 sh -c 'rm -rf node_modules dist && npm ci'`, "", "", ""},
		{"scratch", "", `docker run --rm -v {root}/tmp/job:/x alpine rm -rf /x`, "", "", ""},
		{"a folder of its own", "", `docker run --rm -v {repo}:/work node:22 rm -rf /app /tmp/x ~`, "", "", ""},
		{"a folder nobody can name", "", `docker run --rm -v "$DIR:/work" node:22 rm -rf /work`, "", "", ""},
		{"only some files", "", `docker run --rm -v {repo}:/work node:22 sh -c 'find /work -name "*.pyc" -delete; rm -f /work/x'`, "", "", ""},
	})
}

// kubectl delete -f and -k take away what the files name.
func TestDecideManifests(t *testing.T) {
	l := newLab(t)
	for name, text := range map[string]string{
		"all.yaml":                 "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\n---\napiVersion: v1\nkind: Namespace\nmetadata:\n  labels:\n    app: x\n  name: shop\n",
		"web.yaml":                 "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\nspec:\n  to:\n    kind: Namespace\n    name: shop\n",
		"claim.json":               `{"apiVersion":"v1","kind":"List","items":[{"kind":"PersistentVolumeClaim","metadata":{"name":"data"}}]}`,
		"base/kustomization.yaml":  "resources:\n  - ns.yaml # first\n",
		"base/ns.yaml":             "kind: Namespace\nmetadata:\n  name: shop\n",
		"over/kustomization.yaml":  "resources:\n- ../base\n",
		"round/kustomization.yaml": "resources:\n- ../round\n",
	} {
		file := l.root + "/k8s/" + name
		if err := os.MkdirAll(file[:strings.LastIndex(file, "/")], 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(file, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	for command, refused := range map[string]bool{
		"kubectl delete -f all.yaml":                                       true,
		"kubectl delete --ignore-not-found -f web.yaml -f all.yaml":        true,
		"kubectl delete -f claim.json":                                     true,
		"kubectl delete -f .":                                              true,
		"kubectl delete -k over":                                           true,
		"kubectl kustomize over | kubectl delete -f -":                     true,
		"kustomize build base | kubectl --context prod delete -f -":        true,
		"cat web.yaml all.yaml | kubectl delete -f -":                      true,
		"kubectl delete -f - <<'E'\nkind: Namespace\nmetadata: {}\nE":      true,
		"HOV_GUARD_REMOVE=shop kubectl delete -f all.yaml":                 false,
		"kubectl delete -f web.yaml":                                       false,
		"kubectl delete -k round":                                          false,
		"kubectl delete -f missing.yaml":                                   false,
		"kubectl delete -f https://example.com/all.yaml":                   false,
		"kubectl delete --dry-run=client -f all.yaml":                      false,
		"kubectl --context kind-dev delete -f all.yaml":                    false,
		"kubectl apply -f all.yaml":                                        false,
		"kubectl get -f all.yaml; kubectl delete pod web --grace-period=0": false,
	} {
		a := l.decider().decide(request{Command: command, Cwd: l.root + "/k8s"})
		if (a.Decision == "deny") != refused {
			t.Errorf("%q gave %s\n%s", command, a.Decision, a.Message)
		}
	}
}

// A local Supabase stack is shared by every checkout with its project id.
func TestDecideSupabaseStack(t *testing.T) {
	l := newLab(t)
	for _, folder := range []string{l.repo, l.root + "/tmp/job"} {
		if err := os.MkdirAll(folder+"/supabase", 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(folder+"/supabase/config.toml", []byte("# x\nproject_id = \"shop\"\n"), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	for command, refused := range map[string]bool{
		"supabase stop --no-backup":                          true,
		"pnpm exec supabase stop --no-backup 2>&1 | tail -5": true,
		"supabase stop --no-backup --workdir " + l.repo:      true,
		"HOV_GUARD_REMOVE=shop supabase stop --no-backup":    false,
		"supabase stop":                    false,
		"supabase stop --no-backup --help": false,
		"supabase stop --no-backup --workdir=" + l.root + "/tmp/job":               false,
		"cd " + l.root + "/tmp/job && supabase stop --project-id shop --no-backup": false,
	} {
		a := l.decider().decide(request{Command: command, Cwd: l.repo})
		if (a.Decision == "deny") != refused || refused && !strings.Contains(a.Message, "HOV_GUARD_REMOVE=shop") {
			t.Errorf("%q gave %s\n%s", command, a.Decision, a.Message)
		}
	}
}
