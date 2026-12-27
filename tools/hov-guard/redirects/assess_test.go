package main

import (
	"bytes"
	"encoding/json"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"slices"
	"strings"
	"testing"
)

func TestAssessment(t *testing.T) {
	for _, tc := range []struct{ src, level, reason string }{
		{`git status --short && git diff --stat`, "routine", ""},
		{`printf '%s\n' 'git reset --hard' | wc -l`, "routine", ""},
		{`rg -F 'terraform destroy' docs`, "routine", ""},
		{`cat README 2>/dev/null | head -n 2`, "routine", ""},
		{`git clean -ndx`, "routine", ""},
		{`git clean -f -e --dry-run`, "loss", "git_discard"},
		{`git clean --exclude -f --dry-run`, "routine", ""},
		{`git tag -mdraft sample`, "review", "git"},
		{`git tag -m -d sample`, "review", "git"},
		{`git push origin :`, "review", "git"},
		{`git push origin :draft`, "loss", "git_history"},
		{`tee -- -sample`, "loss", "overwrite"},
		{`find . -newer -delete`, "routine", ""},
		{`find . -newer ./test -delete`, "loss", "removal"},
		{`":" > sample`, "loss", "overwrite"},
		{`: note > sample`, "loss", "overwrite"},
		{`printf %n marker`, "review", "unmodeled"},
		{`printf -- %n marker`, "review", "unmodeled"},
		{`printf %s '%n'`, "routine", ""},
		{`cp -f --no-clobber from to`, "review", "output"},
		{`bash -ec pwd`, "review", "shell"},
		{`env bash -c pwd`, "review", "wrapper"},
		{`printf x > /tmp/../etc/sample`, "review", "output"},
		{`git tag -d example`, "loss", "git_discard"},
		{`git tag -l example`, "review", "git"},
		{`git restore --staged -- file`, "review", "git"},
		{`git restore -SW -- file`, "loss", "git_discard"},
		{`git push --dry-run --force origin demo`, "review", "git"},
		{`git --git-dir=demo reset --hard`, "loss", "git_discard"},
		{`git push origin -- +demo`, "loss", "git_history"},
		{`git diff -S -- --output=example`, "review", "git"},
		{`find demo -name '*.go' -type f -print | sort | uniq -c`, "routine", ""},
		{`find demo -name '-delete' -print`, "routine", ""},
		{`find demo -fprint listing`, "review", "unmodeled"},
		{`file -- demo; diff -u before after; wc -l < demo`, "routine", ""},
		{`wc -l < "$path"`, "review", "input"},
		{`sort -o sorted names`, "review", "unmodeled"},
		{`uniq -c names counts`, "review", "unmodeled"},
		{`file -C -m sample`, "review", "unmodeled"},
		{`diff --paginate before after`, "review", "unmodeled"},
		{`rg -e -- --pre=filter file`, "review", "unmodeled"},
		{`bash '-c' 'git reset --hard'`, "loss", "git_discard"},
		{`bash -c pwd "$arg"`, "review", "expansion"},
		{`bash -c 'printf bad >'`, "review", "shell"},
		{`cp -f from to`, "loss", "overwrite"},
		{`mv -fT from to`, "loss", "overwrite"},
		{`cp -- -f copy`, "review", "output"},
		{`dd if=demo of=copy`, "loss", "overwrite"},
		{`dd if=demo of=/dev/null`, "review", "output"},
		{`printf hi | tee demo`, "loss", "overwrite"},
		{`tee -a demo`, "review", "output"},
		{`tee "$out"`, "review", "dynamic_output"},
		{`: > sample`, "loss", "overwrite"},
		{`> sample`, "loss", "overwrite"},
		{`: > "$path"`, "review", "dynamic_output"},
		{`sudo -n rm -rf -- ./scratch`, "loss", "removal"},
		{`rm --help`, "routine", ""},
		{`terraform apply -destroy=true`, "loss", "infrastructure"},
		{`terraform apply -destroy=false`, "review", "infrastructure"},
		{`git diff -- README --output=example`, "routine", ""},
		{`git diff --output=report`, "review", "git"},
		{`git -c example=value status`, "review", "git"},
		{`rg --pre filter text`, "review", "unmodeled"},
		{`./cat file`, "review", "unmodeled"},
		{`cat "$path"`, "review", "expansion"},
		{`mktemp -d`, "review", "unmodeled"},
		{`printf x > /tmp/example`, "review", "output"},
		{`printf x >> "$path"`, "review", "dynamic_output"},
		{`echo ok | bash`, "review", "shell"},
		{`python3 -`, "review", "interpreter"},
		{`bash -c 'sh -c "date"'`, "review", "shell"},
		{`"$command" argument`, "review", "dispatch"},
		{`printf bad >`, "review", "parse"},
		{"pwd\x00", "review", "parse"},
		{"# only a comment", "review", "empty"},
		{`git -C sample reset --hard HEAD`, "loss", "git_discard"},
		{`git clean -fdx`, "loss", "git_discard"},
		{`git push --force origin example`, "loss", "git_history"},
		{`git stash clear`, "loss", "git_discard"},
		{`terraform -chdir=example destroy`, "loss", "infrastructure"},
		{`tofu apply -destroy`, "loss", "infrastructure"},
		{`terraform plan -destroy`, "review", "infrastructure"},
		{`terraform apply saved.plan`, "review", "infrastructure"},
		{`hcloud server delete example`, "loss", "infrastructure"},
		{`hcloud --context example server delete demo`, "loss", "infrastructure"},
		{`kubectl --context=sample -n demo delete pod example`, "loss", "infrastructure"},
		{`kubectl --context delete describe pod sample`, "review", "infrastructure"},
		{`kubectl delete pod sample --dry-run=client`, "review", "infrastructure"},
		{`kubectl delete pod sample --dry-run=none`, "loss", "infrastructure"},
		{`docker --context sample volume remove demo`, "loss", "infrastructure"},
		{`docker volume inspect rm`, "review", "infrastructure"},
		{`helm --kube-context example uninstall demo`, "loss", "infrastructure"},
		{`helm status uninstall`, "review", "infrastructure"},
		{`aws --profile example s3 rb s3://sample`, "loss", "infrastructure"},
		{`aws s3 rm s3://example --dryrun`, "review", "infrastructure"},
		{`rsync -a --delete source/ dest/`, "loss", "removal"},
		{`rsync -an --delete source/ dest/`, "review", "output"},
		{`rsync -a -- --delete dest/`, "review", "output"},
		{`echo x > /etc/example.conf`, "loss", "protected_write"},
		{`sudo /bin/rm -rf -- "$target"`, "loss", "removal"},
		{`find example -type f -delete`, "loss", "removal"},
		{`bash -c 'rm -r example'`, "loss", "removal"},
		{`echo "$(git reset --hard)"`, "loss", "git_discard"},
		{`cat <(terraform destroy)`, "loss", "infrastructure"},
		{"cat <<'END'\nrm -r sample\nEND", "routine", ""},
		{"bash <<'END'\nrm -r sample\nEND", "loss", "removal"},
		{"cat <<END\n$(git reset --hard)\nEND", "loss", "git_discard"},
	} {
		got := assess(tc.src)
		if got.Assessment != tc.level || tc.reason != "" && !slices.Contains(got.Loss, tc.reason) && !slices.Contains(got.Review, tc.reason) {
			t.Errorf("%q: got %+v, want %s %s", tc.src, got, tc.level, tc.reason)
		}
	}
}

func TestProtectedDestinations(t *testing.T) {
	for _, src := range []string{
		`cp defaults /etc/example.conf`, `sudo -n mv -- draft /etc`,
		`cp -a source .git/config`, `cp -- -file "$HOME/.gitconfig"`,
		`echo x > "$HOME/.bashrc"`, `echo x >> ${HOME}/.ssh/config`,
		`echo x > "$HOME"/.profile`, `echo x > ~/.zshrc`, `echo x > "$HOME/.bash"'rc'`,
		`bash -c 'echo x > "$HOME/.netrc"'`,
		`cp source /etc/example.conf -v`, `cp source -v /etc/example.conf`,
		`cp source /etc/example.conf --`, `sudo -n cp draft "$HOME/.gitconfig" -v`,
		`cp draft "$HOME/.ssh"`, `cp draft "$HOME/.ssh/"`, `cp draft .ssh`,
		`echo x > ~/".bashrc"`, `cp draft ~/".bashrc"`, `cp draft ~/.git`,
		`mv sample /dev/null`, `cp draft /etc/../tmp/review-output`,
	} {
		if got := assess(src); !slices.Contains(got.Loss, "protected_write") {
			t.Errorf("%q: missing protected_write: %+v", src, got)
		}
	}
	for _, src := range []string{
		`cp /etc/example.conf backup`, `mv "$HOME/.bashrc" backup`,
		`cp -t backup /etc/example.conf`, `cp --target-directory=backup /etc/example.conf`,
		`cp -n draft /etc/example.conf`, `cp draft /dev/null`, `cp -- /etc/example.conf`,
		`cp draft "$out"`, `echo x > "$HOME/etc/example"`, `echo x > "$dir/.bashrc"`,
		`echo x > "${HOME:-tmp}/.bashrc"`, `echo x > "$HOME/$name"`,
		`cp source /etc/example.conf -n`, `cp source /etc/example.conf -- out`,
		`cp /etc/example.conf backup -v`, `cp draft ~/"$name"`, `echo x > ~/".bashrc".save`,
	} {
		if got := assess(src); got.Assessment != "review" {
			t.Errorf("%q: want review: %+v", src, got)
		}
	}
	got := assess(`echo x > "$HOME/.bashrc"`)
	if !slices.Contains(got.Review, "dynamic_output") {
		t.Fatalf("lost expansion uncertainty: %+v", got)
	}
}

func TestAdjacentRedirectAssignment(t *testing.T) {
	for _, src := range []string{
		`root=/etc; echo sample > "$root/example.conf"`,
		`root=project; echo sample > "$root/.en"'v'`,
		`root='/var/lib' && printf sample >> "${root}"/example 2>&1`,
		`out="project files/.env"
: > "${out}"`,
		`out=.git/config; > "$out"`,
		`root=/etc; printf sample &> ${root}/example`,
		`bash -c 'out=.profile; echo sample > "$out"'`,
	} {
		got := assess(src)
		if got.Assessment != "loss" || !slices.Contains(got.Loss, "protected_write") ||
			!slices.Contains(got.Review, "dynamic_output") || !slices.Contains(got.Review, "assignment") {
			t.Errorf("%q: missing protection or uncertainty: %+v", src, got)
		}
	}
	for _, src := range []string{
		`root=/tmp; echo sample > "$root/report"`,
		`out=.env; echo sample > "${out}.backup"`,
		`out=/dev/null; echo sample > "$out"`,
		`out=.env; cat < "$out" > backup`,
		`out=.env; echo sample >&"$out"`,
		`out=.env; echo sample > "$other"`,
		`out=.env; out=report; echo sample > "$out"`,
		`out=.env; unset out; echo sample > "$out"`,
		`out=.env echo sample > "$out"`,
		`out=.env & echo sample > "$out"`,
		`out=.env || echo sample > "$out"`,
		`out=.env | echo sample > "$out"`,
		`out=.env; bash -c 'echo sample > "$out"'`,
		`out+=.env; echo sample > "$out"`,
		`out[0]=.env; echo sample > "$out"`,
		`out=.env; echo sample > "${out:-report}"`,
		`out=.env; echo sample > "$out$suffix"`,
		`out=.env; echo "${out:=report}" > "$out"`,
		`out=.env; echo sample > '$out'`,
		`LINENO=.env; printf sample > "$LINENO"`,
		`RANDOM=.env; printf sample > "$RANDOM"`,
		`out='project files/.env'; printf sample > $out`,
		`out='project*/.env'; printf sample > ${out}`,
	} {
		if got := assess(src); got.Assessment != "review" {
			t.Errorf("%q: want review, got %+v", src, got)
		}
	}
}

func TestTruncatingOwnInput(t *testing.T) {
	for _, src := range []string{
		`sort -u ledger > ledger`, `tr a b < entries > ./entries`, `>entries tr a b <entries`,
		`cat -- -draft > '-draft'`, `cat 'my file' 2>my\ file`, `/usr/bin/sort a b &>b`,
		`sort "$src" > "${src}"`, `cat "${dir}/draft" | sort | uniq > "$dir"/draft`,
		`cat x |& sort > x`, `cat notes > notes > log`, `head <notes >|notes`,
		`bash -c 'cat input | sort > input'`, `wc -l items >&items`,
	} {
		checkEffect(t, src, "input_truncated")
		if got := assess(src); got.Assessment != "loss" || !slices.Contains(got.Loss, "input_truncated") {
			t.Errorf("%q: missing input_truncated: %+v", src, got)
		}
	}
	for _, src := range []string{
		`sort -u ledger > report`, `cat file; date > file`, `cat file && echo ok > file`,
		`cat a | sort > b; cat b | sort > a`, `cat file >> file`, `cat file <> file`,
		`cat file 2>&1`, `cat 2 >&2`, `cat - > -`, `cat /dev/null >/dev/null`,
		`echo report > report`, `printf '%s' "$out" > "$out"`, `grep key data > key`,
		`sort -o result input > result`, `sort -t x data > x`, `cat --help > cat`,
		`cat "$a" > "$b"`, `cat "$a" > "${a}.bak"`, `cat '$a' > "$a"`,
		`cat "$RANDOM" > "$RANDOM"`, `cat "$(name)" > "$(name)"`,
		`cat file > alias/../file`, `cat file | (cd other && sort > file)`,
		`printf '%s' 'cat x > x'`, "cat <<'EOF'\ncat x > x\nEOF",
	} {
		checkEffect(t, src, "")
		if got := assess(src); slices.Contains(got.Loss, "input_truncated") {
			t.Errorf("%q: unexpected input_truncated: %+v", src, got)
		}
	}
	got := assess(`sort "$src" > "${src}"`)
	if !slices.Contains(got.Review, "dynamic_output") || !slices.Contains(got.Review, "expansion") {
		t.Errorf("lost uncertainty: %+v", got)
	}
}

func TestFilterProgramIsNotAnInput(t *testing.T) {
	t.Setenv("src", "ledger")
	for _, cmd := range []string{`sed 's/a/b/'`, `grep -F -- word`, `awk '1'`, `jq -r '.field'`} {
		if got := assess(cmd + ` ledger >ledger`); !slices.Contains(got.Loss, "input_truncated") {
			t.Errorf("%q: missed file operand: %+v", cmd, got)
		}
	}
	for _, src := range []string{
		`sed script input >script`, `grep -F word data >word`, `awk program input >program`,
		`jq .field input >.field`, `grep -e patterns input >patterns`, `cat "$src" >ledger`,
		`cat ledger --help > ledger`, `sort ledger --version > ledger`, `cat ledger --help | sort > ledger`,
		`awk '1' OFS=sample > OFS=sample`, `awk '1' OFS=sample | sort > OFS=sample`,
		`awk '1' x=y ledger >x=y`, `head -n 5 ledger >5`, `uniq input output >output`,
		`uniq - output >output`, `sort -u "$src" >&"$src"`, `cat .//x > /x`,
		`cat input | { cd elsewhere; sort >input; }`, `cat file | (cd other && sort >file)`,
		`cat "$src/ledger"* > "${src}/ledger*"`, `cat "$src/ledger"$n > "${src}/ledger"`,
		`sort a -t sep >sep`, `cat <x | sort >y; head <y | wc >x`,
	} {
		if got := assess(src); slices.Contains(got.Loss, "input_truncated") {
			t.Errorf("%q: unexpected input match: %+v", src, got)
		}
	}
}

func TestFilterInputBoundaries(t *testing.T) {
	for _, src := range []string{
		`cat -- ledger --help >ledger`, `awk '1' ./OFS=sample >OFS=sample`, `awk '1' x=y ledger >ledger`,
		`sort "$src/ledger"'.txt' > "${src}/ledger.txt"`, `(sort ledger) >ledger`,
		`cat ledger | (sort >ledger)`, `cat ledger | { sort >ledger; }`, `cat ledger | (sort) >ledger`,
		`cat ledger | { sort; } >ledger`, `cat ledger//file >ledger/file`, `cat ledger/./file >ledger/file`,
		`grep -f patterns input >patterns`, `grep -e word input >input`,
		`head -n 5 ledger >ledger`, `tail -n 5 ledger >ledger`, `uniq ledger >ledger`,
	} {
		if got := assess(src); !slices.Contains(got.Loss, "input_truncated") {
			t.Errorf("%q: missed input: %+v", src, got)
		}
	}
}

func TestAllSignalsSurvive(t *testing.T) {
	got := assess(`unknown_tool; git reset --hard; rm sample; git reset --hard; cat > "$target"`)
	if got.Assessment != "loss" || !slices.Equal(got.Loss, []string{"git_discard", "removal"}) || !slices.Equal(got.Review, []string{"dynamic_output", "unmodeled"}) {
		t.Fatal(got)
	}
}

func TestAssessmentWire(t *testing.T) {
	var input, out bytes.Buffer
	for _, src := range []string{`echo git reset --hard`, `python3 check.py`, `sh -c "git reset --hard"`, `git reset --hard; cat "$var"`, strings.Repeat("a", (256<<10)+1)} {
		if err := json.NewEncoder(&input).Encode(src); err != nil {
			t.Fatal(err)
		}
	}
	if err := stream(&input, &out, true); err != nil {
		t.Fatal(err)
	}
	want := `{"assessment":"routine"}
{"assessment":"review","review":["interpreter"]}
{"assessment":"loss","loss":["git_discard"]}
{"assessment":"loss","loss":["git_discard"],"review":["expansion"]}
{"assessment":"review","review":["size"]}
`
	if out.String() != want {
		t.Fatal(out.String())
	}
	if got := analyze(`bash '-c' 'echo ok > output'`); len(got.Shells) != 1 || got.Shells[0].Body != nil {
		t.Fatal("quoted option changed legacy output", got)
	}
}

func TestAssessmentStreamIsInert(t *testing.T) {
	dir := t.TempDir()
	marker, existing := filepath.Join(dir, "private-marker"), filepath.Join(dir, "private-existing")
	if err := os.WriteFile(existing, []byte("untouched"), 0600); err != nil {
		t.Fatal(err)
	}
	var input, out bytes.Buffer
	match := `sort "` + existing + `" > "` + existing + `"`
	for _, src := range []string{`printf hello > ` + marker, `bash -c 'touch ` + marker + `'`, `rm ` + existing, `echo 'private`, `pwd`, match, `bash -c '` + match + `'`} {
		if err := json.NewEncoder(&input).Encode(src); err != nil {
			t.Fatal(err)
		}
	}
	if err := stream(&input, &out, true); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(marker); !os.IsNotExist(err) {
		t.Fatal("marker created or inaccessible", err)
	}
	if data, err := os.ReadFile(existing); err != nil || string(data) != "untouched" {
		t.Fatal("existing file changed or removed", err)
	}
	if strings.Contains(out.String(), "private") || strings.Count(out.String(), "\n") != 7 || strings.Count(out.String(), "input_truncated") != 2 {
		t.Fatal(out.String())
	}
	for _, bad := range []string{`null`, `{"command":"pwd"}`, `"unfinished`, "\xff", strings.Repeat("a", 1<<20)} {
		out.Reset()
		if err := stream(strings.NewReader(bad), &out, true); err == nil || out.Len() != 0 {
			t.Fatal("accepted invalid batch")
		}
	}
}
