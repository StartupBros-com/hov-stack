package main

import "testing"

func TestShellHandoff(t *testing.T) {
	const data = " <<'END'\nprintf x > \"$out\"\nEND\n"
	for _, program := range []string{"cat", "wc -c", "bash", "sh -s"} {
		r := analyze(program + data)
		if !r.Heredoc || r.Outputs == nil || len(r.Outputs) != 0 {
			t.Fatal(program, r)
		}
		if program == "cat" || program == "wc -c" {
			if len(r.Shells) != 0 {
				t.Fatal(program, r)
			}
			continue
		}
		if len(r.Shells) != 1 || r.Shells[0].Source != "heredoc" {
			t.Fatal(program, r)
		}
		body := r.Shells[0].Body
		if body == nil || len(body.Outputs) != 1 || body.Outputs[0].Target != "dynamic" || body.Outputs[0].Offset != 9 {
			t.Fatal(program, body)
		}
	}
	r := analyze(`bash -c 'date > "$out"' 2>err`)
	if len(r.Outputs) != 1 || len(r.Shells) != 1 || r.Shells[0].Source != "command" || len(r.Shells[0].Body.Outputs) != 1 {
		t.Fatal(r)
	}
}

func TestUnknownShellInput(t *testing.T) {
	for _, cmd := range []string{`bash -c "$code"`, `cat | sh`, `bash script`, "bash <<END\n$command\nEND", "bash <<'END' <file\ndate\nEND"} {
		r := analyze(cmd)
		if len(r.Shells) != 1 || r.Shells[0].Source != "unknown" || r.Shells[0].Body != nil {
			t.Fatal(cmd, r)
		}
	}
	r := analyze(`bash -c 'sh -c "date > out"'`)
	if len(r.Shells) != 1 || r.Shells[0].Body == nil || len(r.Shells[0].Body.Shells) != 1 || r.Shells[0].Body.Shells[0].Body != nil {
		t.Fatal(r)
	}
}
