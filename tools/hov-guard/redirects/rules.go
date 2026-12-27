package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"regexp"
	"slices"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// The person an agent works for can add rules of their own: commands that destroy
// nothing here and still need their go, such as a deploy, a purchase, or printing a
// credential. They live in guard-rules.json in the overlay, and the calling hook names
// that file when a command could meet one of them.
//
// A rule is matched against one command at a time, as the shell would run it: the
// program, then its words, one space between them. Whitespace inside a word becomes
// inWord, so a pull request whose text mentions a merge is not a merge.

// houseRule is one of those rules.
type houseRule struct {
	Name     string   `json:"name"`
	Agents   []string `json:"agents"`   // the agents it holds for, every agent when empty
	Programs []string `json:"programs"` // the programs it is about
	Words    []string `json:"words"`    // read by the hook: without all of these the rule cannot apply
	Match    []string `json:"match"`    // the command matches each of these
	Unless   string   `json:"unless"`   // and does not match this
	Text     string   `json:"text"`     // and the text of the whole command matches this
	Reason   string   `json:"reason"`

	match        []*regexp.Regexp
	unless, text *regexp.Regexp
}

const ruleHouse = "house"

const inWord = "\x00"

// anyFlags is what {flags} stands for in a pattern: any options, each with or without a
// value. The file can define more such names, for its patterns and its reasons.
const anyFlags = `(?:-\S+(?: [^-\s]\S*)? )*`

// readRules reads the rules that hold for an agent. A file that is wrong in any part is
// an error, since the wrong part may be the rule this command meets.
func readRules(path, agent string) ([]houseRule, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var file struct {
		About  string            `json:"about"`
		Define map[string]string `json:"define"`
		Rules  []houseRule       `json:"rules"`
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&file); err != nil {
		return nil, err
	}
	names := []string{"{flags}", anyFlags}
	for name, text := range file.Define {
		names = append(names, "{"+name+"}", text)
	}
	fill := strings.NewReplacer(names...).Replace
	var held []houseRule
	for _, r := range file.Rules {
		if r.Name == "" || r.Reason == "" || len(r.Programs) == 0 {
			return nil, fmt.Errorf("rule %q needs a name, a reason and at least one program", r.Name)
		}
		read := func(pattern string) *regexp.Regexp {
			re, bad := regexp.Compile(fill(pattern))
			if bad != nil {
				err = fmt.Errorf("rule %q: %w", r.Name, bad)
			}
			return re
		}
		for _, pattern := range r.Match {
			r.match = append(r.match, read(pattern))
		}
		if r.Unless != "" {
			r.unless = read(r.Unless)
		}
		if r.Text != "" {
			r.text = read(r.Text)
		}
		if err != nil {
			return nil, err
		}
		r.Reason = fill(r.Reason)
		if len(r.Agents) == 0 || slices.Contains(r.Agents, agent) {
			held = append(held, r)
		}
	}
	return held, nil
}

// launchers run the program named further along in their own words. Those marked true take
// words of their own before it, so any of their words may be the program.
var launchers = map[string]bool{
	"npx": false, "pnpx": false, "bunx": false, "pnpm": false, "npm": false, "yarn": false, "bun": false,
	"uv": false, "uvx": false, "pipx": false, "poetry": false, "pipenv": false,
	"doppler": false, "op": false, "dotenv": false, "dotenvx": false, "source": false, ".": false,
	"mise": true, "direnv": true, "flock": true, "watch": true, "parallel": true, "script": true,
	"chronic": true, "unbuffer": true, "strace": true, "ltrace": true, "systemd-run": true,
	"unshare": true, "runuser": true, "setpriv": true, "taskset": true,
}

// beforeProgram are the words of a launcher that the program, or another option, follows.
var beforeProgram = map[string]bool{
	"exec": true, "run": true, "dlx": true, "x": true, "tool": true, "-y": true, "--yes": true,
	"-q": true, "--quiet": true, "-s": true, "--silent": true, "-r": true, "--recursive": true,
}

// launched finds the words of a launcher that may be the program it runs: the first plain
// word, or one that may be an option's value instead. `npm view acme` runs no acme.
func launched(words []string) (at []int) {
	for i, w := range words {
		switch {
		case i > 0 && words[i-1] == "--":
			return append(at, i)
		case beforeProgram[w] || strings.HasPrefix(w, "-"):
		case i > 0 && strings.HasPrefix(words[i-1], "-") && !beforeProgram[words[i-1]] || w == "workspace" || i > 0 && words[i-1] == "workspace":
			at = append(at, i)
		default:
			return append(at, i)
		}
	}
	return at
}

// scriptFile finds the script file among a shell's words, or -1: it was given its script
// as text (-c), reads it from its input (-s), or only checks it (-n).
func scriptFile(words []string) int {
	for i := 0; i < len(words); i++ {
		switch w := words[i]; {
		case w == "--rcfile" || w == "--init-file":
			i++
		case strings.HasPrefix(w, "--"):
		case len(w) > 1 && (w[0] == '-' || w[0] == '+'):
			if strings.ContainsAny(w, "cns") {
				return -1
			}
			if strings.ContainsAny(w, "oO") {
				i++ // `-euo pipefail`
			}
		default:
			return i
		}
	}
	return -1
}

// texters are the launchers that take a whole command as one word.
var texters = map[string]bool{"flock": true, "watch": true, "parallel": true, "script": true, "runuser": true}

// house applies the rules to one command.
func (d *decider) house(run running, sh *shell) {
	if len(d.rules) == 0 {
		return
	}
	words := make([]string, len(run.args))
	for i, a := range run.args {
		switch {
		case a.known && !a.all:
			words[i] = a.text
		case i < len(run.raw):
			words[i] = joinParts.Replace(written(sh, run.raw[i]))
		}
	}
	d.ruled(run.name, words)
	anywhere, launcher := launchers[run.name]
	switch {
	case shells[run.name]:
		// `bash deploy.sh` runs deploy.sh.
		if i := scriptFile(words); i >= 0 {
			d.ruled(words[i], words[i+1:])
		}
	case run.name == "find":
		for i, w := range words[:max(0, len(words)-1)] {
			if w == "-exec" || w == "-execdir" || w == "-ok" || w == "-okdir" {
				d.ruled(words[i+1], words[i+2:])
			}
		}
	case launcher && !anywhere:
		for _, i := range launched(words) {
			d.ruled(words[i], words[i+1:])
		}
	case launcher:
		for i, w := range words {
			d.ruled(w, words[i+1:])
			if texters[run.name] && strings.ContainsAny(w, " \t\n") {
				d.inside(sh, func(in *shell) {
					in.depth++
					d.script(w, in)
				})
			}
		}
	}
}

// version is what a program's name can end in: `acme@latest`, `python3.12`.
var version = regexp.MustCompile(`^([^@]+)@.*$|^(python3)\.\d+$`)

// ruled refuses a program and its words when a rule matches them.
func (d *decider) ruled(program string, args []string) {
	if strings.ContainsAny(program, " \t\n") {
		return // a script, which is read as one
	}
	name := version.ReplaceAllString(filepath.Base(program), "$1$2")
	line := ""
	for _, r := range d.rules {
		if !slices.Contains(r.Programs, name) {
			continue
		}
		if line == "" {
			if n := len(args); n > 0 && (args[n-1] == "--help" || args[n-1] == "-h") {
				return // prints how to use it
			}
			parts := []string{name}
			for _, a := range args {
				parts = append(parts, strings.Join(strings.Fields(a), inWord))
			}
			line = strings.Join(parts, " ")
		}
		if slices.ContainsFunc(r.match, func(re *regexp.Regexp) bool { return !re.MatchString(line) }) ||
			r.unless != nil && r.unless.MatchString(line) ||
			r.text != nil && !r.text.MatchString(d.typed) && !r.text.MatchString(strings.ReplaceAll(d.typed, `\"`, `"`)) {
			continue
		}
		d.refuse(answer{Rule: ruleHouse, Target: r.Name, Fixed: true},
			"hov-guard refused this command before it ran. Nothing was run.", r.Reason,
			"This is a rule of the person you work for. Stop, and tell them the exact command and why it is needed. "+
				"Do not reword it or reach the same end another way. They can run it in a terminal of their own.")
		return
	}
}

// betweenCommands is what may stand between two commands in a script nobody could parse.
var betweenCommands = regexp.MustCompile("[;&|()`\n]+")

// ruledText applies the rules to a script the parser could not read, one line at a time.
func (d *decider) ruledText(text string) {
	for _, line := range betweenCommands.Split(joinParts.Replace(text), -1) {
		words := strings.Fields(line)
		for i, w := range words {
			d.ruled(w, words[i+1:])
		}
	}
}
