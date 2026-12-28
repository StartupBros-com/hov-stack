//go:build unix

package git

import (
	"path/filepath"
	"strings"
	"testing"
)

// What Terraform is told to let go of has to be said in a way that Terraform can read.
func TestAPushToATemporaryFolderAndTheWayOut(t *testing.T) {
	const start = `git init -q --bare ../remote.git; git remote add origin "$(cd .. && pwd)/remote.git"
printf 'provider "aws" {}\nresource "aws_s3_bucket" "logs" {}\n' >main.tf
git add main.tf; git commit -qm start; git push -q -u origin main
echo 'provider "aws" {}' >main.tf; git commit -qam less
`
	scratch := setUp(t, "")
	scratch.sh(scratch.repo, start)
	if _, stderr, code := scratch.run(scratch.repo, "git push"); code != 0 || strings.Contains(stderr, "hov-guard refused") {
		t.Errorf("a push to a temporary folder was held up (%d): %s", code, stderr)
	}
	b := setUp(t, elsewhereFlag)
	b.sh(b.repo, start)
	_, stderr, code := b.run(b.repo, "git push")
	_, block, _ := strings.Cut(stderr, "put this in its place:\n")
	block, _, _ = strings.Cut(block, "git: If it is meant to go")
	block = strings.TrimSuffix(strings.ReplaceAll(block, "git: ", ""), "\n")
	if want := "  removed {\n    from = aws_s3_bucket.logs\n    lifecycle {\n      destroy = false\n    }\n  }"; code == 0 || block != want {
		t.Fatalf("the way out (%d) is %q, not %q", code, block, want)
	}
	b.sh(b.repo, "cat >>main.tf <<'E'\n"+block+"\nE\ngit commit -qam 'let go'")
	if _, stderr, code := b.run(b.repo, "git push"); code != 0 {
		t.Errorf("the way out does not work: %s", stderr)
	}
}

// A clone that lacks the contents of files is checked by what it has, and fetches nothing for it.
func TestAPushFromAPartialClone(t *testing.T) {
	b := setUp(t, elsewhereFlag)
	b.sh(b.repo, `mkdir infra other; printf 'provider "aws" {}\nresource "aws_s3_bucket" "logs" {}\n' | tee infra/main.tf >other/main.tf
for i in 1 2 3; do echo "# $i" >other/$i.tf; done
git add infra other; git commit -qm start
git init -q --bare ../remote.git; git --git-dir ../remote.git config uploadpack.allowFilter true
git push -q "$(cd .. && pwd)/remote.git" main
cd ..; git clone -q -b main --filter=blob:none --sparse "file://$PWD/remote.git" part
cd part; git config user.name a; git config user.email a@example.com; git sparse-checkout set infra
echo '# more' >>infra/main.tf; git commit -qam more`)
	part := filepath.Join(filepath.Dir(b.repo), "part")
	missing := func() string {
		out, _ := b.sh(part, "GIT_NO_LAZY_FETCH=1 git rev-list --objects --all --missing=print | grep -c '^?'")
		return strings.TrimSpace(out)
	}
	before := missing()
	if _, stderr, code := b.run(part, "git push origin HEAD:refs/heads/more"); code != 0 {
		t.Errorf("held up: %s", stderr)
	}
	if after := missing(); before == "0" || before != after {
		t.Errorf("%s objects were missing before, %s after", before, after)
	}
	b.sh(part, `echo 'provider "aws" {}' >infra/main.tf; git commit -qam less`)
	if _, stderr, code := b.run(part, "git push origin HEAD:refs/heads/more"); code == 0 || !strings.Contains(stderr, "aws_s3_bucket.logs") {
		t.Errorf("not refused (%d): %s", code, stderr)
	}
}

// A push is what turns a line taken out of a Terraform configuration into a plan that
// destroys the thing. Each case starts from a server and a bucket the remote knows.
func TestAPushThatTakesAServerOut(t *testing.T) {
	const start = `git init -q --bare ../remote.git; git remote add origin ../remote.git
mkdir -p infra
cat >infra/main.tf <<'E'
terraform {
  backend "s3" {}
}
resource "hcloud_server" "web" {
  name = "web"
}
resource "aws_s3_bucket" "logs" {
  bucket = "logs"
}
E
echo '# app' >README.md
git add infra README.md; git commit -qm start; git push -q -u origin main
`
	const (
		off    = "python3 - <<'E'\np='infra/main.tf'; s=open(p).read(); i=s.index('resource \"hcloud'); j=s.index('resource \"aws'); open(p,'w').write(s[:i]+'/*\\n'+s[i:j]+'*/\\n'+s[j:])\nE\ngit commit -qam 'temp: disable the server'\n"
		all    = "sed -i '1i /*' infra/main.tf; echo '*/' >>infra/main.tf; git commit -qam 'disable all of it'\n"
		less   = "python3 - <<'E'\np='infra/main.tf'; s=open(p).read(); i=s.index('resource \"hcloud'); j=s.index('resource \"aws'); open(p,'w').write(s[:i]+s[j:])\nE\n"
		bare   = "python3 - <<'E'\np='infra/main.tf'; s=open(p).read(); open(p,'w').write(s[s.index('resource'):])\nE\n"
		back   = "git revert -n HEAD; git commit -qm back\n"
		update = "sed -i 's/\"logs\"$/\"audit\"/' infra/main.tf; git commit -qam update\n"
	)
	for _, c := range []struct{ name, then, call, says string }{
		{"commented out", off, "git push", "hcloud_server.web"},
		{"to a branch of its own", "git switch -qc grafana\n" + off, "git push -u origin grafana", "hcloud_server.web"},
		{"with more work after it", off + "echo more >>README.md; git commit -qam more\n", "git push origin HEAD:main", "hcloud_server.web"},
		{"by the name of another branch", "git switch -qc grafana\n" + off + "git switch -q main\n", "git push origin grafana", "hcloud_server.web"},
		{"every branch", "git switch -qc grafana\n" + off + "git switch -q main\n", "git push --all", "hcloud_server.web"},
		{"from a folder in it", off, "cd infra && git push", "hcloud_server.web"},
		{"from elsewhere", off, `cd / && git -C "$OLDPWD" push`, "hcloud_server.web"},
		{"two things", off + "python3 - <<'E'\np='infra/main.tf'; s=open(p).read(); open(p,'w').write(s[:s.index('resource \"aws')])\nE\ngit commit -qam less\n",
			"git push", "HOV_GUARD_REMOVE=aws_s3_bucket.logs:hcloud_server.web in front"},
		{"a whole file", all, "git push", "aws_s3_bucket.logs"},
		{"beside a tag", off + "git tag v1\n", "git push origin tag v1 main", "hcloud_server.web"},
		{"by what a setting says", "git switch -qc grafana\n" + off + "git switch -q main; git config remote.origin.push refs/heads/grafana:refs/heads/main\n", "git push", "hcloud_server.web"},
		{"from a branch named like the folder", "git switch -qc infra\n" + off, "git push origin infra", "hcloud_server.web"},
		{"beside a branch that has it from a merge", "git switch -qc gone\n" + off + "HOV_GUARD_REMOVE=hcloud_server.web git push -q origin gone; git switch -qc one main; echo '# one' >infra/one.tf; git add infra; git commit -qm one; git merge -q --no-edit gone; git switch -qc two main\n" + off + "git commit -q --amend -m two\n",
			"git push origin one two", "hcloud_server.web"},
		{"every branch by a pattern", "git switch -qc feature/grafana\n" + off + "git switch -q main\n", "git push origin 'refs/heads/*:refs/heads/*'", "hcloud_server.web"},
		{"the branches both sides have", "git push -q origin main:grafana; git switch -qc grafana\n" + off + "git switch -q main\n", "git push origin :", "hcloud_server.web"},
		{"the same by a setting", "git push -q origin main:grafana; git switch -qc grafana\n" + off + "git switch -q main; git config push.default matching\n", "git push", "hcloud_server.web"},
		{"while merging", "git switch -qc other; sed -i 's/\"logs\"$/\"audit\"/' infra/main.tf; git commit -qam update; git push -q origin other; git switch -q main; echo '# mine' >>infra/main.tf; git commit -qam mine; git merge -q --no-commit other\n" + less + "git commit -qam merge\n",
			"git push", "hcloud_server.web"},
		{"where only terraform init has been", bare + "echo >infra/.terraform.lock.hcl; git add infra; git commit -qm plain; git push -q\n" + off, "git push", "hcloud_server.web"},
		{"another one named", off, "HOV_GUARD_REMOVE=aws_s3_bucket.logs git push", "hcloud_server.web"},

		{"named", off, "HOV_GUARD_REMOVE=hcloud_server.web git push", ""},
		{"a branch that is not sent", "git switch -qc wip\n" + off + "git switch -q main; echo more >>README.md; git commit -qam more; git config push.default matching\n", "git push", ""},
		{"only tags", "git tag v1\n" + off, "git push origin --tags", ""},
		{"an ordinary change", update, "git push", ""},
		{"no change to it", "echo more >>README.md; git commit -qam more\n", "git push", ""},
		{"put back before the push", off + back, "git push", ""},
		{"never published", "printf 'resource \"hcloud_server\" \"trial\" {}\\n' >infra/trial.tf; git add infra; git commit -qm try; git rm -q infra/trial.tf; git commit -qm 'no trial'\n", "git push", ""},
		{"published by another", "git switch -qc other\n" + off + "HOV_GUARD_REMOVE=hcloud_server.web git push -q origin other:main; git switch -q main; echo mine >>README.md; git commit -qam mine; git fetch -q; git merge -q --no-edit origin/main\n", "git push", ""},
		{"a dry run", off, "git push --dry-run", ""},
		{"a branch deleted there", "git push -q origin main:old\n" + off, "git push origin --delete old", ""},
		{"nothing to compare with", "git remote remove origin; git init -q --bare ../new.git; git remote add new ../new.git\n" + off, "git push new main", ""},
	} {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			b := setUp(t, elsewhereFlag)
			b.sh(b.repo, start+c.then)
			before, _ := b.sh(b.repo, "git --git-dir ../remote.git for-each-ref")
			_, stderr, code := b.run(b.repo, c.call)
			after, _ := b.sh(b.repo, "git --git-dir ../remote.git for-each-ref")
			if c.says == "" {
				if code != 0 || strings.Contains(stderr, "hov-guard refused") {
					t.Errorf("held up (%d): %s", code, stderr)
				}
				return
			}
			if code == 0 || !strings.Contains(stderr, refusal) || !strings.Contains(stderr, c.says) {
				t.Errorf("not refused as it should be (%d): %s", code, stderr)
			}
			if before != after {
				t.Errorf("the remote changed: %s", after)
			}
			if _, stderr, code = b.run(b.repo, "HOV_GUARD_GIT=off; export HOV_GUARD_GIT; "+c.call); code != 0 {
				t.Errorf("git itself turns this push down, so the case shows nothing: %s", stderr)
			}
		})
	}
}
