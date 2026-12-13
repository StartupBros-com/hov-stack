package main

import (
	"bytes"
	"strings"
	"testing"
)

func TestInventory(t *testing.T) {
	// Expected in source order, not assumed execution order.
	for _, tc := range []struct{ cmd, want string }{
		{`printf 'a > b' # >> ignored`, ""},
		{`[[ a > b ]] && ((n >>= 2))`, ""},
		{`printf x >file an_arg 2>err 3>&2- 4>&- <data`, "truncate:relative truncate:relative"},
		{`cat &>out &>>log 7<>state >|final`, "truncate:relative append:relative read_write:relative clobber:relative"},
		{`echo x >&filename; echo x >&"$stream"`, "truncate:relative ambiguous:dynamic"},
		{`printf x > /tmp/a > /tmp/../out 2> /dev/null`, "truncate:tmp_spelling truncate:absolute truncate:null"},
		{`printf x >'/tmp/$literal' 2>./two\ words`, "truncate:tmp_spelling truncate:relative"},
		{`printf x >"/tmp/$name" > ~user/out > /tmp/a* > {a,b}`, "truncate:dynamic truncate:dynamic truncate:dynamic truncate:dynamic"},
		{`>first printf '%s' "$(printf x >>second)"`, "truncate:relative append:relative"},
		{`cat < <(date 2>err) | wc -c >out`, "truncate:relative truncate:relative"},
		{`if test -n "$a"; then date > one; else date > two; fi`, "truncate:relative truncate:relative"},
		{`for i in a b; do echo "$i" > "$i"; done`, "truncate:dynamic"},
		{"cat <<'END' > 'out'\n$(date > ignored)\nEND", "truncate:relative"},
		{"cat <<END\n$(date > inner)\nEND", "truncate:relative"},
		{`printf '%s' 'tool >data' | wc -c`, ""},
	} {
		got := analyze(tc.cmd)
		var summary []string
		for _, out := range got.Outputs {
			summary = append(summary, out.Mode+":"+out.Target)
		}
		if got.Outputs == nil || strings.Join(summary, " ") != tc.want {
			t.Errorf("%q: got %+v, want %s", tc.cmd, got, tc.want)
		}
	}
}

func TestHintsDoNotResolveTargets(t *testing.T) {
	for _, tc := range []struct{ cmd, hint string }{
		{`for i in a b; do date > /tmp/out-$i.txt; done`, "tmp_loop_leaf"},
		{`for i in a b; do date > "/tmp/run/${i}"; done`, "tmp_loop_leaf"},
		{`for i in a b; do date > "$i"; done`, "loop_leaf"},
		{`for i in a b; do date > /tmp/../out-$i; done`, "loop_leaf"},
		{`for i in a b; do date > /tmp/$i/out; done`, ""},
		{`for i in a b; do date > "$dir/$i"; done`, ""},
		{`for i in a b; do date > "/tmp/${i:-x}"; done`, ""},
		{`for i in a b; do date > "/tmp/${!i}"; done`, ""},
		{`for i in a b; do date > "/tmp/$i-$i"; done`, ""},
		{`for i in a b; do i=c; date > /tmp/$i; done`, ""},
		{`for i in a b; do (date > /tmp/$i); done`, ""},
		{`for i in a "$b"; do date > /tmp/$i; done`, ""},
		{`for i in a ../b; do date > /tmp/$i; done`, ""},
		{`for i; do date > /tmp/$i; done`, ""},
		{`d=$(mktemp -d /tmp/run.XXXXXX) && date > "${d}/out"`, ""},
		{`p=$(mktemp); date > "$p"`, ""},
		{`d=/tmp/stage; date > "$d/out"`, ""},
		{`d=/tmp/stage; date > "${d:-fallback}/out"`, ""},
		{`d=/tmp/stage; date > "$d/$name"`, ""},
		{`d=/tmp/stage; date > "$d/../out"`, ""},
		{`d=/tmp/stage; date > $d/out`, ""},
		{`d=/tmp/stage date > "$d/out"`, ""},
		{`d=/tmp/stage; read d; date > "$d/out"`, ""},
		{`d=/tmp/stage || date > "$d/out"`, ""},
		{`d=$(mktemp -u); date > "$d"`, ""},
		{`d=$(mktemp -d); date > "$d"`, ""},
		{`d=$(mktemp); date > "$d/out"`, ""},
	} {
		r := analyze(tc.cmd)
		if len(r.Outputs) != 1 || r.Outputs[0].Target != "dynamic" || r.Outputs[0].Hint != tc.hint {
			t.Errorf("%q: got %+v, want dynamic and hint %q", tc.cmd, r, tc.hint)
		}
	}
}

func TestBatch(t *testing.T) {
	var buf bytes.Buffer
	in := `"echo private >"` + "\n" + `"date > private\u0000"` + "\n" + `"echo π >private"` + "\n" + `"printf '>'"` + "\n"
	if err := run(strings.NewReader(in), &buf); err != nil {
		t.Fatal(err)
	}
	want := `{"shape":"unknown","outputs":null}
{"shape":"unknown","outputs":null}
{"shape":"single","outputs":[{"offset":8,"mode":"truncate","target":"relative"}]}
{"shape":"single","outputs":[]}
`
	if buf.String() != want {
		t.Fatalf("unexpected batch output %s", buf.String())
	}
	for _, bad := range []string{"null", `{"cmd":"date"}`, `"unfinished`, strings.Repeat("x", 1<<20), "\"\xff\""} {
		buf.Reset()
		if err := run(strings.NewReader(bad), &buf); err == nil || buf.Len() != 0 {
			t.Error("accepted invalid input")
		}
	}
}
