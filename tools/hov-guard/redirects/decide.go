package main

import (
	"bufio"
	"bytes"
	"cmp"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"regexp"
	"slices"
	"strings"
	"sync/atomic"
	"time"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// The --decide mode answers a guard that runs before a command does: would this
// command, as written, destroy something this machine cannot get back? It runs nothing
// and removes nothing. It reads the command with a shell parser, places the folders
// that are written out in it, and asks the keep package about them as they are on disk
// now, which is the question the rm stand-in asks when a removal runs.
//
// The stand-in sees every rm that is found through PATH, whatever script calls it, so
// this mode leaves to it what it cannot read: a path held in a variable is judged when
// it has become a path. What the stand-in never sees is refused here when in doubt: an
// rm run in a way that goes around PATH, and a find that deletes all it finds. So are
// a few commands no folder check covers: writing over a disk, and destroying cloud
// servers or a repository.

// request is one command a guard is about to let run, and the folder it would run in.
type request struct {
	Command   string `json:"command"`
	Cwd       string `json:"cwd"`
	NoStandIn bool   `json:"noStandIn"` // the calling hook cannot confirm runtime coverage
	Rules     string `json:"rules"`     // the file of house rules this command could meet, "" for none
	Agent     string `json:"agent"`     // which agent asks: a rule can hold for some of them only
	Removes   string `json:"removes"`   // in place of a command: a folder Remove-Item is about to delete
	Meant     string `json:"meant"`     // and what HOV_GUARD_REMOVE holds there
	Scripted  bool   `json:"-"`         // a stand-in asks, for a call a script made
}

// answer is what the guard is told. Only a refusal carries more than Decision, except
// that Rule on an allow says the check did not finish and why.
type answer struct {
	Decision string `json:"decision"` // "allow" or "deny"
	Rule     string `json:"rule,omitempty"`
	Target   string `json:"target,omitempty"`
	Fixed    bool   `json:"fixed,omitempty"` // true when no override clears it
	Message  string `json:"message,omitempty"`
	KeepsRm  bool   `json:"keepsRm,omitempty"` // on ruleUnchecked: the command leaves the name rm alone, so a stand-in first on PATH would check it
}

// Rules a command is refused under, besides the reasons of the keep package.
const (
	ruleUnchecked  = "unchecked"      // a removal nothing checks, of a folder that is not written out
	ruleDisk       = "disk"           // writing over a disk or a partition of this machine
	ruleWSL        = "distribution"   // deleting a whole WSL distribution
	ruleCloud      = "infrastructure" // destroying cloud servers and their disks
	ruleRepo       = "repository"     // deleting a repository, a release, an issue or a gist on GitHub
	ruleVisibility = "visibility"     // changing who can see a repository
	ruleSecret     = "secret"         // handing a file of credentials to GitHub
	ruleWindows    = "windows"        // erasing a disk or a user's folder on the Windows side
	ruleSlow       = "slow"           // the check ran out of time
	ruleFault      = "fault"          // the check itself failed
	ruleUnread     = "unread"         // the parser could not read the command
)

const (
	refused   = "hov-guard refused this command before it ran. Nothing was removed."
	unwritten = "hov-guard refused this command before it ran. Nothing was written."
	askFirst  = "This one has no override. If it really is meant, stop and ask the person you work for: they can run it in a terminal of their own."
)

// How long one command may take to judge. A search below a very large folder can take
// longer; what happens then depends on whether anything else will check the removal.
var patience = 3 * time.Second

// Shells inside shells are read this deep.
const maxDepth = 6

// Above this size a command is not read: no command an agent types is this long, and
// the parser's time grows with it.
const maxCommand = 1 << 20

type decider struct {
	where   keep.Where
	homeVar string // what ~ and $HOME stand for in the command's shell, "" when unknown
	device  func(path string) (block bool, busy string)
	removal func(cwd string, operands []string, onPurpose string) keep.Verdict
	timeout <-chan time.Time // when to stop waiting; nil is patience from now

	away     bool                // the script runs on another machine or inside WSL: judge its paths as text
	apart    bool                // on another machine, where localhost is not this one; WSL shares it
	sent     []*syntax.Redirect  // over ssh, the redirections ssh itself was given
	typed    string              // the whole command, as the agent wrote it
	moves    *bool               // whether it may change the Kubernetes cluster in use, once asked
	scripted bool                // the call comes from a script, not from what the agent typed
	plugin   bool                // the plugin asks: rules that lead to this repository's own tools do not hold
	rules    []houseRule         // the house rules that hold for the agent asking
	purpose  []string            // HOV_GUARD_REMOVE values written in the command
	homeless bool                // the script sets HOME itself, so ~ and $HOME are not known
	cdpath   bool                // CDPATH is set, so a cd to a plain name may go somewhere else
	unread   string              // the scripts nobody could read, "" when all were read
	broken   string              // where the first of them stops being shell, and why
	unseen   bool                // one of them runs where the stand-in is not on PATH
	busy     bool                // the command has run something that could write a Terraform plan
	unsteady map[string]bool     // the variables whose value cannot be followed, see vars.go
	disks    map[string]diskHeld // what the script's variables hold, as far as it is a disk, see disks.go
	defined  map[string]bool     // the functions the command defines
	adrift   bool                // no variable's can
	jobs     []job               // judgements that search the disk, put off until the command is read
	cleared  []keep.Verdict      // refusals an override in the command let through
	refusal  atomic.Pointer[answer]
	launched map[*syntax.Word]bool // the words judged as the program of a launcher
	box      bool                  // the commands read now run in a container: none of its files are here
	within   *container            // but for the ones it was given
	cells    bool                  // Python and JavaScript code comes from cells of omp, which have a shell of their own
	native   bool                  // the command was typed in PowerShell itself, with no shell in between
	brings   bool                  // the stand-ins are on PATH only for a command that brings them
	calls    atomic.Bool           // this one runs a script that names a program with one
	saves    atomic.Bool           // and one that keeps settings for good, PATH maybe
	unsure   atomic.Bool           // it deletes a folder that the text does not tell
	missing  atomic.Bool           // a shell is given a script that cannot be read
	blind    atomic.Bool           // code runs that is not written in the command, see unseen.go
	wrote    map[string][]string   // the files the command has written out itself, and what may be in them
	codeRead atomic.Int64          // how much code and SQL has been read from files
	hears    chan heard            // takes in the scripts the command runs, nil when nobody asks for them
	scripts  atomic.Int64          // how much of its scripts has been read
	// open is true until everything the stand-in will not check again has been judged.
	open atomic.Bool
}

// job is one judgement that may take a while: a search below the folders a removal
// names.
type job struct {
	unchecked bool // nothing checks this removal when it runs
	run       func()
}

func newDecider() *decider {
	d := &decider{where: keep.Here(), device: blockDevice}
	d.removal = d.where.Removal
	if home := os.Getenv("HOME"); filepath.IsAbs(home) {
		d.homeVar = filepath.Clean(home)
	}
	return d
}

// shell is what a script's shell knows when it reaches a command.
type shell struct {
	cwd    string // the folder relative paths start from, "" once nobody can say
	named  string // that folder as the shell names it ($PWD), a link in the name kept
	moved  int    // how many times the script has changed folder
	skip   string // why an rm found from here is not the stand-in, "" when it is
	prefix string // temporary environment of an enclosing eval, not a change to the caller
	depth  int
	src    string            // the script being read
	over   bool              // in a loop over the files of supabase/migrations/
	pipe   *syntax.BinaryCmd // only its immediate right operand receives the left's stdout
	fresh  string            // cwd is not known, but it is this folder in one the script itself made
	maybe  string            // it is, if the last cd worked
	made   []string          // the folders the script has made; never written to in place
	strict bool              // set -e: it stops at a cd that does not work
	env    string            // what it has exported, and the files it has read settings from
	vars   map[string]string // what the script has set so far, "" when nobody can say; never written to in place
}

// written gives a part of the script being read as it stands there.
func (sh *shell) written(part syntax.Node) string {
	from, to := part.Pos().Offset(), part.End().Offset()
	if !part.Pos().IsValid() || from > to || to > uint(len(sh.src)) {
		return ""
	}
	return sh.src[from:to]
}

func (sh *shell) skipReason() string {
	if sh.skip != "" {
		return sh.skip
	}
	return sh.prefix
}

// lost forgets where the script is.
func (sh *shell) lost() { sh.cwd, sh.named, sh.fresh, sh.maybe = "", "", "", "" }

// Spellings that only this check covers. A command the parser cannot read is refused
// when it holds one of them, since the stand-in will not see what it does.
var uncovered = regexp.MustCompile(`\b(sudo|doas|busybox|toybox|find|terraform|tofu|hcloud|kubectl|helm|pulumi|aws|gcloud|gsutil|az|doctl|eksctl|flyctl|heroku|vercel|wrangler|netlify|firebase|railway|neonctl|turso|pscale|rclone|s3cmd|s5cmd|azcopy|redis-cli|mongosh|mongorestore|pg_restore|mkfs|mke2fs|mkdosfs|mkntfs|mkexfatfs|mkswap|wipefs|blkdiscard|shred|sgdisk|sfdisk|fdisk|gdisk|parted|cryptsetup|btrfs|ddrescue|nvme|sg_format|badblocks|nwipe|hdparm|mdadm|diskutil|lvreduce|lvresize|diskpart|vssadmin|wbadmin|wmic|powershell|PowerShell|pwsh|cmd\.exe|format\.com|scrub|wipe|api\.github\.com|api\.hetzner\.cloud|lvremove|vgremove|pvremove|zpool|zfs|rsync|rimraf|wsl|dd|gh|docker|podman|supabase|dropdb|pg_dropcluster|psql|mysql|mariadb|sqlite3|prisma|manage\.py|django-admin|rails|rake|artisan|doctrine|alembic|sequelize|typeorm|knex|drizzle-kit|ecto|flyway|liquibase)\b|>|/dev/|command\s+-\w*p|env\s+-|exec\s+-|/rm\b|PATH=|HOV_GUARD_RM=`)

// Match the hook's fallback for words joined across quotes or escapes.
var joinParts = strings.NewReplacer("\\\n", "", `\`, "", `'`, "", `"`, "")

func uncoveredIn(text string) bool {
	return uncovered.MatchString(text) || uncovered.MatchString(joinParts.Replace(text))
}

// decide judges one command. A refusal found before the time ran out stands. Past
// that, doubt allows a command whose removals the stand-in checks when they run, and
// refuses one that nothing else checks.
func (d *decider) decide(req request) answer {
	if len(req.Command) > maxCommand {
		// Judged as text, like a script the parser could not read.
		if req.NoStandIn || uncoveredIn(req.Command) {
			return answer{Decision: "deny", Rule: ruleUnread, Message: strings.Join([]string{refused,
				fmt.Sprintf("This command is longer than hov-guard reads (%d bytes), and the guard cannot confirm that a runtime check covers it.", maxCommand),
				"Run the step that needs it as a short command of its own."}, "\n")}
		}
		return answer{Decision: "allow", Rule: ruleUnread}
	}
	// The shell that runs the command is started from the same environment as this
	// check, so a CDPATH set here is set there.
	d.cdpath = d.cdpath || os.Getenv("CDPATH") != ""
	d.typed, d.scripted = req.Command, req.Scripted
	if req.Rules != "" {
		rules, err := readRules(req.Rules, req.Agent)
		if err != nil {
			return answer{Decision: "deny", Rule: ruleHouse, Fixed: true, Message: strings.Join([]string{
				"hov-guard refused this command before it ran. Nothing was run.",
				"A rule of the person you work for may cover it, and the rules could not be read: " + err.Error() + ".",
				"Repair " + req.Rules + ", then run the command again."}, "\n")}
		}
		d.rules = rules
	}
	d.open.Store(true)
	done := make(chan struct{})
	var fault atomic.Bool
	go func() {
		defer close(done)
		defer func() {
			if recover() != nil {
				fault.Store(true)
			}
		}()
		sh := &shell{}
		if req.NoStandIn {
			sh.skip = "the hook cannot confirm an active rm stand-in first on PATH"
		}
		// The folder the command starts in, by the name it was given and as the folder
		// that name leads to.
		if name := filepath.Clean(req.Cwd); filepath.IsAbs(req.Cwd) && !ofTheRun("", name) {
			sh.cwd, sh.named = name, name
			if real, err := filepath.EvalSymlinks(name); err == nil {
				sh.cwd = real
			}
		}
		if req.Removes != "" {
			d.meantOnWindows(sh.cwd, req.Meant)
			d.removes(running{name: "powershell", cwd: sh.cwd}, req.Removes)
		} else {
			d.script(req.Command, sh)
		}
		d.ruledText(d.unread)
		if d.unread != "" && (d.unseen || uncoveredIn(d.unread)) {
			what := "hov-guard could not read part of this command as shell and cannot confirm that a runtime check covers it."
			if d.broken != "" {
				what = "hov-guard could not read this as shell, " + d.broken + ", so it cannot tell what this would remove."
			}
			how := "Run that step as a command of its own, written plainly."
			if d.broken != "" {
				how = "If a quote closes too early there, such as an apostrophe inside '...', mend it. Or write the script to a file and run that."
			}
			d.refuse(answer{Rule: ruleUnread}, refused, what, how)
		}
		// The judgements nothing repeats go first, so running out of time on the
		// others can allow the command.
		slices.SortStableFunc(d.jobs, func(a, b job) int {
			switch {
			case a.unchecked == b.unchecked:
				return 0
			case a.unchecked:
				return -1
			}
			return 1
		})
		for _, j := range d.jobs {
			if d.settled() {
				break
			}
			if !j.unchecked {
				d.open.Store(false)
			}
			j.run()
		}
		d.open.Store(false)
	}()
	timeout := d.timeout
	if timeout == nil {
		timeout = time.After(patience)
	}
	late := false
	select {
	case <-done:
	case <-timeout:
		late = true
	}
	if r := d.refusal.Load(); r != nil {
		return *r
	}
	rule, how := "", ""
	switch {
	case late:
		rule, how = ruleSlow, "in time"
	case fault.Load():
		rule, how = ruleFault, "because of a fault in hov-guard, not in the command; report it"
	case d.unread != "":
		// Nothing in the part that could not be read needs this check: a plain rm in
		// it is checked when it runs.
		return answer{Decision: "allow", Rule: ruleUnread}
	default:
		return answer{Decision: "allow"}
	}
	if !d.open.Load() {
		return answer{Decision: "allow", Rule: rule}
	}
	return answer{Decision: "deny", Rule: rule, Message: strings.Join([]string{refused,
		"hov-guard could not finish checking this command " + how + ", so it cannot say that everything the command removes is checked when it runs.",
		"Run the removal as plain `rm -r` with the hov-guard stand-in active and first on PATH, or ask the person you work for."}, "\n")}
}

func (d *decider) refuse(a answer, lines ...string) {
	a.Decision = "deny"
	a.Message = strings.Join(lines, "\n")
	if cur := d.refusal.Load(); cur == nil || (a.Fixed && !cur.Fixed) {
		d.refusal.Store(&a)
	}
}

// settled reports a refusal nothing later in the command can outrank.
func (d *decider) settled() bool {
	r := d.refusal.Load()
	return r != nil && r.Fixed
}

// lose keeps a script nobody could read for decide to look at as text. One that runs
// where the stand-in is not on PATH is refused whatever it says.
func (d *decider) lose(text, skip string) {
	d.unread += text + "\n"
	if skip != "" {
		d.unseen = true
	}
}

// written gives the text a word was written as in the script being read.
func written(sh *shell, w *syntax.Word) string {
	from, to := int(w.Pos().Offset()), int(w.End().Offset())
	if !w.Pos().IsValid() || from > to || to > len(sh.src) {
		return sh.src
	}
	return sh.src[from:to]
}

// script reads one shell script: the command itself, or one handed to a shell inside
// it. A script the parser cannot read is kept for decide to look at as text.
func (d *decider) script(text string, sh *shell) {
	if sh.depth > maxDepth || strings.IndexByte(text, 0) >= 0 {
		d.lose(text, sh.skipReason())
		return
	}
	outer, launched := sh.src, d.launched
	sh.src, d.launched = text, nil // a loop in it is read twice, from two folders
	defer func() { sh.src, d.launched = outer, launched }()
	file, err := syntax.NewParser(syntax.Variant(syntax.LangBash)).Parse(strings.NewReader(text), "")
	if err != nil {
		var at syntax.ParseError
		if errors.As(err, &at) && d.broken == "" {
			d.broken = fmt.Sprintf("line %d, column %d: %s", at.Pos.Line(), at.Pos.Col(), at.Text)
			if sh.depth > 0 {
				d.broken = "in the script it hands to a shell, " + d.broken
			}
		}
		d.lose(text, sh.skipReason())
		return
	}
	if runsUnseen(file, false) {
		d.blind.Store(true)
	}
	// What the whole script says about HOME and about folders to remove on purpose is
	// read first, because both change how a word earlier in it is judged.
	var named []*syntax.Word
	var inputs pipelineFiles
	if strings.Contains(text, ">") {
		inputs = make(pipelineFiles)
	}
	syntax.Walk(file, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.Stmt:
			// Visit each pipeline once, before the control-flow walk copies
			// statements or revisits a loop with a different working folder.
			if inputs != nil && !d.box && !d.settled() && inputs.overlaps(x) {
				d.refuse(answer{Rule: "input_truncated", Fixed: true}, unwritten,
					"A redirect can empty a file before this command or pipeline reads it.",
					"Write to a separate file and verify the result before replacing the input.")
			}
		case *syntax.Assign:
			if x.Name == nil {
				break
			}
			switch x.Name.Value {
			case "HOME":
				d.homeless = true
			case "CDPATH":
				d.cdpath = true
			case keep.Named:
				if x.Value != nil {
					named = append(named, x.Value)
				}
			}
		case *syntax.Word:
			// Any bare word that could hand a program another HOME leaves ~ unknown. A
			// folder to remove on purpose counts only where it is set: here as an
			// assignment, or as a word env or sudo takes as one (see call).
			if len(x.Parts) > 0 {
				if lit, ok := x.Parts[0].(*syntax.Lit); ok {
					d.homeless = d.homeless || strings.HasPrefix(lit.Value, "HOME=")
					d.cdpath = d.cdpath || strings.HasPrefix(lit.Value, "CDPATH=")
				}
			}
		case *syntax.CallExpr:
			// In quotes the same word is a setting where something takes settings, and
			// only text anywhere else: echo "HOME=$HOME" sets nothing.
			if slices.ContainsFunc(x.Args, setter) {
				d.homeless = d.homeless || slices.ContainsFunc(x.Args, homeSetting)
			}
		case *syntax.DeclClause:
			for _, a := range x.Args {
				if a.Name == nil && a.Value != nil && homeSetting(a.Value) {
					d.homeless = true
				}
			}
		}
		return true
	})
	for _, w := range named {
		d.meant(w)
	}
	d.settle(file)
	d.noteDisks(file)
	d.stmts(file.Stmts, sh)
}

func (d *decider) stmts(list []*syntax.Stmt, sh *shell) {
	for _, st := range list {
		d.stmt(st, sh)
	}
}

// inside runs part of a script that has a shell of its own: what it changes ends with
// it.
func (d *decider) inside(sh *shell, run func(*shell)) {
	in := *sh
	run(&in)
}

// branch runs part of a script that may or may not run. If it changes folder, nobody
// can say afterwards where the script is.
func (d *decider) branch(sh *shell, run func(*shell)) {
	in, wrote := *sh, maps.Clone(d.wrote)
	run(&in)
	d.perhaps(wrote)
	if in.moved != sh.moved {
		sh.lost()
		sh.moved = in.moved
	}
	if sh.skip == "" {
		sh.skip = in.skip
	}
	sh.vars = agreed(sh.vars, in.vars)
	sh.env = in.env
}

// loop reads the body of a loop. A body that changes folder starts its next pass from
// somewhere else, so it is read once more from a folder nobody knows.
func (d *decider) loop(sh *shell, run func(*shell)) {
	was := sh.moved
	d.branch(sh, run)
	if sh.moved != was {
		d.branch(sh, run)
	}
}

// chain lists the parts of `a && b && c` in the order they run.
func chain(st *syntax.Stmt) []*syntax.Stmt {
	if b, ok := st.Cmd.(*syntax.BinaryCmd); ok && b.Op == syntax.AndStmt && !st.Negated && !st.Background && !st.Coprocess && len(st.Redirs) == 0 {
		return append(chain(b.X), b.Y)
	}
	return []*syntax.Stmt{st}
}

func (d *decider) stmt(st *syntax.Stmt, sh *shell) {
	if st == nil || d.settled() {
		return
	}
	if st.Background || st.Coprocess {
		copied := *st
		copied.Background, copied.Coprocess = false, false
		d.inside(sh, func(in *shell) { d.stmt(&copied, in) })
		return
	}
	if st.Negated {
		// What hangs on `! cd x` runs when the cd did not work: if the statement
		// changes folder, nobody can say where the script is after it.
		plain := *st
		plain.Negated = false
		d.branch(sh, func(in *shell) { d.stmt(&plain, in) })
		return
	}
	// Redirects open in the shell's current directory, before even a cd takes effect.
	redirs, at := d.filledRedirs(st.Redirs, sh), sh.cwd
	for _, r := range redirs {
		if !d.away && !d.box && d.sensitiveTruncation(r, sh) {
			d.refuse(answer{Rule: "protected_write", Fixed: true}, unwritten,
				"This redirect can erase Git metadata or a credential file. Write to a separate file instead.", askFirst)
			return
		}
	}
	if !d.box {
		d.redirected(redirs, sh.cwd)
	}
	// Commands inside this statement's own words run too: $(...), `...`, <(...).
	syntax.Walk(st, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.Stmt:
			return x == st
		case *syntax.CmdSubst:
			// $(...) is mostly there for what it prints, such as a token to apply with.
			was := d.busy
			d.inside(sh, func(in *shell) { d.stmts(x.Stmts, in) })
			d.busy = was || d.busy && planning.MatchString(sh.src[x.Pos().Offset():x.End().Offset()])
			return false
		case *syntax.ProcSubst:
			d.inside(sh, func(in *shell) { d.stmts(x.Stmts, in) })
			return false
		}
		return true
	})
	switch c := st.Cmd.(type) {
	case *syntax.CallExpr:
		d.call(st, c, sh)
	case *syntax.DeclClause:
		for _, a := range c.Args {
			if why := unhooked(a); why != "" && sh.skip == "" {
				sh.skip = why
			}
		}
		d.set(c.Args, sh)
		if c.Variant.Value == "export" || c.Variant.Value == "declare" {
			sh.env += " " + sh.written(c)
			for _, a := range c.Args {
				if a.Naked && a.Name != nil {
					sh.env += " " + a.Name.Value + "=" + d.value(a.Name.Value, sh)
				}
			}
		}
	case *syntax.BinaryCmd:
		switch c.Op {
		case syntax.Pipe, syntax.PipeAll:
			d.inside(sh, func(in *shell) { d.stmt(c.X, in) })
			d.inside(sh, func(in *shell) {
				in.pipe = c
				d.stmt(c.Y, in)
			})
		case syntax.AndStmt:
			// Only the first part is sure to run. Each later part runs from where the
			// ones before it leave the script, and only if they all worked: after
			// `test -d x && cd /tmp`, nobody can say where the script is.
			parts := append(chain(c.X), c.Y)
			d.stmt(parts[0], sh)
			d.branch(sh, func(in *shell) {
				for _, part := range parts[1:] {
					in.worked()
					d.stmt(part, in)
				}
			})
		default:
			// The second part runs only when the first did not work. If the first
			// changes folder, that is from wherever it stopped: `cd /tmp || rm -r x`
			// removes x from the folder the script was in, not from /tmp.
			was := sh.moved
			d.stmt(c.X, sh)
			d.branch(sh, func(in *shell) {
				if in.moved != was {
					in.lost()
				}
				d.stmt(c.Y, in)
			})
			if ends(c.Y) {
				sh.worked()
			}
		}
	case *syntax.Subshell:
		d.inside(sh, func(in *shell) { d.stmts(c.Stmts, in) })
	case *syntax.Block:
		d.stmts(c.Stmts, sh)
	case *syntax.IfClause:
		// The body runs from where its condition leaves the script.
		for clause := c; clause != nil; clause = clause.Else {
			d.branch(sh, func(in *shell) {
				d.stmts(clause.Cond, in)
				d.stmts(clause.Then, in)
			})
		}
	case *syntax.WhileClause:
		sh.forget(c)
		d.loop(sh, func(in *shell) {
			was := in.moved
			d.stmts(c.Cond, in)
			if c.Until && in.moved != was {
				// The body of `until cd x` runs while the cd does not work.
				in.lost()
			}
			d.stmts(c.Do, in)
		})
	case *syntax.ForClause:
		sh.forget(c)
		d.loop(sh, func(in *shell) {
			in.over = in.over || in.overMigrations(c)
			d.stmts(c.Do, in)
		})
	case *syntax.CaseClause:
		for _, item := range c.Items {
			d.branch(sh, func(in *shell) { d.stmts(item.Stmts, in) })
		}
	case *syntax.FuncDecl:
		if d.defined == nil {
			d.defined = map[string]bool{}
		}
		d.defined[c.Name.Value] = true
		// The body runs wherever the function is called, from a folder nobody knows here.
		set := sh.vars
		d.branch(sh, func(in *shell) {
			in.lost()
			in.vars = nil
			d.stmt(c.Body, in)
		})
		sh.vars = set
	case *syntax.TimeClause:
		d.stmt(c.Stmt, sh)
	case *syntax.CoprocClause:
		d.inside(sh, func(in *shell) { d.stmt(c.Stmt, in) })
	}
	d.writes(st, at, sh)
	d.busy = d.busy || slices.ContainsFunc(st.Redirs, fillsPlan)
}

// A word as far as it can be read without running anything.
type word struct {
	text  string
	known bool
	all   bool // the word was <text>/*: everything in the folder, not the folder itself
	// A word that is not known may still be a pattern for names in a folder that is.
	in, glob string
	disk     diskHeld // nor is it known when it names a disk that is picked while the command runs
}

func (d *decider) read(w *syntax.Word) word {
	got := d.reads(w)
	if strings.ContainsRune(got.text+got.in, elsewhere) {
		return word{}
	}
	return got
}

// Characters a backslash in front of changes nothing about: the shell removes the
// backslash and keeps the character.
const ordinary = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.,:@%+=/ "

// unslash removes the backslashes from text written outside quotes, when each one
// stands in front of an ordinary character.
func unslash(s string) (string, bool) {
	if !strings.Contains(s, `\`) {
		return "", false
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] != '\\' {
			b.WriteByte(s[i])
			continue
		}
		if i+1 >= len(s) || strings.IndexByte(ordinary, s[i+1]) < 0 {
			return "", false
		}
	}
	return b.String(), true
}

// unslashed gives the parts of a word as the shell leaves them where that takes no
// guessing: \rm is rm, and $'rm' with no backslash inside is rm. Every other part is
// handed back as it was written.
func unslashed(parts []syntax.WordPart) []syntax.WordPart {
	var out []syntax.WordPart
	for i, part := range parts {
		var plain syntax.WordPart
		switch p := part.(type) {
		case *syntax.Lit:
			if s, ok := unslash(p.Value); ok {
				held := *p
				held.Value = s
				plain = &held
			}
		case *syntax.SglQuoted:
			if p.Dollar && !strings.Contains(p.Value, `\`) {
				held := *p
				held.Dollar = false
				plain = &held
			}
		}
		if plain == nil {
			continue
		}
		if out == nil {
			out = slices.Clone(parts)
		}
		out[i] = plain
	}
	if out == nil {
		return parts
	}
	return out
}

func (d *decider) reads(w *syntax.Word) word {
	parts := unslashed(w.Parts)
	if len(parts) == 0 {
		return word{known: true}
	}
	if s, ok := literal(parts, false); ok {
		return word{text: s, known: true}
	}
	// What find and xargs take as punctuation: \( \) \; \! and {}, which no shell
	// expands.
	if lit, ok := parts[0].(*syntax.Lit); ok && len(parts) == 1 {
		switch lit.Value {
		case `\(`, `\)`, `\;`, `\!`, `\,`, `\+`:
			return word{text: lit.Value[1:], known: true}
		}
		if strings.Contains(lit.Value, "{}") {
			held := *lit
			held.Value = strings.ReplaceAll(lit.Value, "{}", "\x00")
			if s, ok := literal([]syntax.WordPart{&held}, false); ok {
				return word{text: strings.ReplaceAll(s, "\x00", "{}"), known: true}
			}
		}
	}
	all := false
	if last, ok := parts[len(parts)-1].(*syntax.Lit); ok {
		switch {
		case len(parts) == 1 && last.Value == "*":
			return word{text: ".", known: true, all: true}
		case strings.HasSuffix(last.Value, "/*"):
			cut := *last
			cut.Value = strings.TrimSuffix(last.Value, "/*")
			parts = append(slices.Clone(parts[:len(parts)-1]), &cut)
			all = true
		}
	}
	text, ok := d.path(parts)
	if ok && all && text == "" {
		text = "/"
	}
	if last, lit := parts[len(parts)-1].(*syntax.Lit); !ok && lit {
		if folder, pattern := filepath.Split(last.Value); aGlob.MatchString(pattern) && (folder != "" || len(parts) == 1) {
			cut := *last
			cut.Value = folder
			if in, ok := d.path(append(slices.Clone(parts[:len(parts)-1]), &cut)); ok {
				return word{in: in, glob: pattern}
			}
		}
	}
	return word{text: text, known: ok, all: all}
}

// aGlob is a pattern for the last part of a path that the shell and Go's filepath.Match
// read the same way, but for the ! of [!.], which matching sees to.
var aGlob = regexp.MustCompile(`^(?:[A-Za-z0-9_,:@%+=*?-]|\[[0-9A-Za-z_]+\]|\[0-9\]|\.(?:\[!\.\]|[A-Za-z0-9_*?-]))(?:[A-Za-z0-9_.,:@%+=*?-]|\[[0-9A-Za-z_]+\]|\[0-9\])*$`)

// path reads a word that is written out, or that starts at the home folder: ~, ~/x,
// $HOME/x, ${HOME}/x, "$HOME/x" or "$HOME"/x. Any other expansion leaves it unknown,
// and so does a home folder the command sets itself.
func (d *decider) path(parts []syntax.WordPart) (string, bool) {
	if s, ok := literal(parts, false); ok {
		return s, true
	}
	if d.homeVar == "" || d.homeless || len(parts) == 0 {
		return "", false
	}
	if lit, ok := parts[0].(*syntax.Lit); ok && (lit.Value == "~" || strings.HasPrefix(lit.Value, "~/")) {
		rest := append([]syntax.WordPart{&syntax.Lit{Value: lit.Value[1:]}}, parts[1:]...)
		s, ok := literal(rest, false)
		return d.homeVar + s, ok
	}
	if rest, ok := leadingParamSuffix(parts, "HOME"); ok && (rest == "" || strings.HasPrefix(rest, "/")) {
		return d.homeVar + rest, true
	}
	return "", false
}

var assigns = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*=`)

// assignment reads a word of the form NAME=value, as env and sudo take before the
// program they run: bare, or with quotes around the whole word ("NAME=$value",
// 'NAME=value'). The value is the rest of the word, read or not.
func assignment(w *syntax.Word) (name string, value *syntax.Word, ok bool) {
	if len(w.Parts) == 0 {
		return "", nil, false
	}
	inner := w.Parts
	double, _ := w.Parts[0].(*syntax.DblQuoted)
	switch first := w.Parts[0].(type) {
	case *syntax.SglQuoted:
		if first.Dollar || !assigns.MatchString(first.Value) {
			return "", nil, false
		}
		name, rest, _ := strings.Cut(first.Value, "=")
		held := *first
		held.Value = rest
		return name, &syntax.Word{Parts: append([]syntax.WordPart{&held}, w.Parts[1:]...)}, true
	case *syntax.DblQuoted:
		if first.Dollar || len(first.Parts) == 0 {
			return "", nil, false
		}
		inner = first.Parts
	}
	lit, isLit := inner[0].(*syntax.Lit)
	if !isLit || !assigns.MatchString(lit.Value) {
		return "", nil, false
	}
	name, rest, _ := strings.Cut(lit.Value, "=")
	parts := slices.Clone(inner[1:])
	if rest != "" {
		parts = append([]syntax.WordPart{&syntax.Lit{Value: rest}}, parts...)
	}
	if double != nil {
		held := *double
		held.Parts = parts
		parts = append([]syntax.WordPart{&held}, w.Parts[1:]...)
	}
	return name, &syntax.Word{Parts: parts}, true
}

// setters are the programs and builtins that take NAME=value words as settings.
var setters = map[string]bool{"env": true, "sudo": true, "doas": true, "export": true,
	"declare": true, "typeset": true, "local": true, "readonly": true}

// setter reads the name as the shell leaves it: \env and "env" are env.
func setter(w *syntax.Word) bool {
	name, ok := literal(unslashed(w.Parts), false)
	return ok && setters[filepath.Base(name)]
}

// setting reads a word that env and sudo take as NAME=value: one written as an
// assignment, or one that reads as an assignment once its quotes are taken off
// ("NAME"=value, NA'ME'=value).
func setting(a word, raw *syntax.Word) (name string, value *syntax.Word, ok bool) {
	if name, value, ok := assignment(raw); ok {
		return name, value, true
	}
	if !a.known || a.all || !assigns.MatchString(a.text) {
		return "", nil, false
	}
	name, rest, _ := strings.Cut(a.text, "=")
	return name, &syntax.Word{Parts: []syntax.WordPart{&syntax.SglQuoted{Value: rest}}}, true
}

// lead writes the text a word starts with, its quotes and backslashes taken off, as
// far as that text is written out.
func lead(parts []syntax.WordPart, b *strings.Builder) bool {
	for _, part := range parts {
		switch p := part.(type) {
		case *syntax.Lit:
			b.WriteString(strings.ReplaceAll(p.Value, `\`, ""))
		case *syntax.SglQuoted:
			if p.Dollar {
				return false
			}
			b.WriteString(p.Value)
		case *syntax.DblQuoted:
			if p.Dollar || !lead(p.Parts, b) {
				return false
			}
		default:
			return false
		}
	}
	return true
}

func homeSetting(w *syntax.Word) bool {
	var b strings.Builder
	lead(w.Parts, &b)
	return strings.HasPrefix(b.String(), "HOME=")
}

// variable reports a word the shell may turn into no word at all, or into several: one
// variable and nothing else outside quotes ($X, ${X}), or every item of a list inside
// them ("${X[@]}", "$@").
func variable(w *syntax.Word) bool {
	if len(w.Parts) != 1 {
		return false
	}
	part := w.Parts[0]
	quoted, isQuoted := part.(*syntax.DblQuoted)
	if isQuoted {
		if quoted.Dollar || len(quoted.Parts) != 1 {
			return false
		}
		part = quoted.Parts[0]
	}
	p, ok := part.(*syntax.ParamExp)
	if !ok || p.Param == nil {
		return false
	}
	if !isQuoted || p.Param.Value == "@" {
		return true
	}
	index, ok := p.Index.(*syntax.Word)
	return ok && index.Lit() == "@"
}

// dashed reports a word whose text starts with a dash, whatever follows it, in double
// quotes or out of them.
func dashed(w *syntax.Word) bool {
	if len(w.Parts) == 0 {
		return false
	}
	first := w.Parts[0]
	if quoted, ok := first.(*syntax.DblQuoted); ok && !quoted.Dollar && len(quoted.Parts) > 0 {
		first = quoted.Parts[0]
	}
	lit, ok := first.(*syntax.Lit)
	return ok && len(lit.Value) > 1 && lit.Value[0] == '-'
}

// Wrappers with an option that takes the stand-in off PATH for the program they run.
var emptying = map[string]string{"env": "-i", "exec": "-c", "command": "-p"}

const (
	whyPath = "PATH is replaced before it runs"
	whyOff  = "HOV_GUARD_RM=off switches the check off for it"
)

// unhooked says why an assignment takes the stand-in out of the way of the commands
// it reaches: a PATH that does not carry the old one along, or the stand-in's switch.
func unhooked(a *syntax.Assign) string {
	if a.Name == nil || a.Append || a.Naked { // PATH+=:/opt/x adds to the end, export PATH changes nothing
		return ""
	}
	return unhooks(a.Name.Value, a.Value)
}

func unhooks(name string, value *syntax.Word) string {
	switch name {
	case "PATH":
		keeps := false
		if value != nil {
			syntax.Walk(value, func(node syntax.Node) bool {
				if p, ok := node.(*syntax.ParamExp); ok && p.Param != nil && p.Param.Value == "PATH" {
					keeps = true
				}
				return true
			})
		}
		if !keeps {
			return whyPath
		}
	case "HOV_GUARD_RM":
		if value != nil {
			if s, ok := literal(value.Parts, false); ok && s == "off" {
				return whyOff
			}
		}
	}
	return ""
}

// wrapper is a program that only runs another program.
type wrapper struct {
	short string   // one-letter options whose value is the next word
	long  []string // long options whose value is the next word
	lead  int      // words before the program that are not options
	skip  string   // why an rm it runs is not the stand-in
	sets  bool     // takes NAME=value words before the program
	same  bool     // runs the program in this shell, as a builtin would
	other bool     // runs the program as another user, whose home is not this one
}

var wrappers = map[string]wrapper{
	"sudo": {short: "ugCDRThprtU", sets: true, other: true, skip: "it runs under sudo, which finds rm on a PATH of its own",
		long: []string{"--user", "--group", "--close-from", "--chdir", "--chroot", "--command-timeout", "--host", "--prompt", "--other-user", "--role", "--type"}},
	"doas":    {short: "uC", other: true, skip: "it runs under doas, which finds rm on a PATH of its own"},
	"env":     {short: "uC", long: []string{"--unset", "--chdir"}, sets: true},
	"command": {same: true},
	"builtin": {same: true},
	"exec":    {short: "a"},
	"nohup":   {},
	"sshpass": {short: "pfdP"},
	"nice":    {short: "n", long: []string{"--adjustment"}},
	"ionice":  {short: "cn", long: []string{"--class", "--classdata"}},
	"timeout": {short: "sk", long: []string{"--signal", "--kill-after"}, lead: 1},
	"stdbuf":  {short: "ioe", long: []string{"--input", "--output", "--error"}},
	"setsid":  {},
	"time":    {short: "fo", long: []string{"--format", "--output"}},
	"xargs": {short: "IELnPsda",
		long: []string{"--max-args", "--max-procs", "--max-lines", "--max-chars", "--delimiter", "--arg-file", "--eof", "--process-slot-var"}},
	"busybox": {skip: "busybox runs an rm of its own"},
	"toybox":  {skip: "toybox runs an rm of its own"},
}

// running is the program a command ends up running, past the wrappers.
type running struct {
	name   string
	args   []word
	raw    []*syntax.Word // the words args was read from, one for one
	cwd    string         // "" when unknown
	skip   string
	piped  bool           // more arguments arrive on standard input
	inside bool           // runs in a process of its own, so it cannot move this shell
	other  bool           // runs as another user
	away   bool           // runs on another machine
	boxed  bool           // runs inside a container
	within *container     // the one whose files it deletes
	login  bool           // sudo -i or -s: with no program, a shell
	named  []*syntax.Word // HOV_GUARD_REMOVE values a wrapper sets for the program
	path   bool           // named by its path, and so not the one that is first on PATH
	file   string         // that path
	set    string         // what is exported before it, and the command as it is written
}

// unwrap reads past the wrappers. It reports false when a word it must understand is
// not written out, or when the wrapper runs no program.
func unwrap(words []word, raw []*syntax.Word, run *running) bool {
	for hops := 0; hops < 16; hops++ {
		// Between a wrapper and the program it runs, a word that is one variable is
		// taken for nothing: `sudo -- $X rm` is read as far as the rm.
		for hops > 0 && len(words) > 1 && !words[0].known && variable(raw[0]) {
			words, raw = words[1:], raw[1:]
		}
		if len(words) == 0 && run.login {
			run.name = "sh"
			return true
		}
		if len(words) == 0 || !words[0].known || words[0].all {
			return false
		}
		name := words[0].text
		base := strings.TrimSuffix(filepath.Base(name), exe)
		w, wraps := wrappers[base]
		if !wraps {
			if base == "rm" && strings.Contains(name, "/") && run.skip == "" {
				run.skip = "it names rm by a full path, which goes around the one on PATH"
			}
			run.name, run.args, run.raw = base, words[1:], raw[1:]
			if run.path = strings.Contains(name, "/"); run.path {
				run.file = name
			}
			return true
		}
		note := func(why string) {
			if run.skip == "" {
				run.skip = why
			}
		}
		note(w.skip)
		if !w.same {
			run.inside = true
		}
		if w.other {
			run.other = true
		}
		i := 1
		for ; i < len(words); i++ {
			a := words[i]
			if w.sets {
				if _, _, sets := setting(a, raw[i]); sets {
					break
				}
			}
			if !a.known {
				// An option whose value is not written out is passed over. So is a
				// word that is one variable, which is taken for options: `env $FLAGS
				// sudo rm` is read as far as the sudo. Anything else is the word the
				// wrapper takes first, or the program.
				if dashed(raw[i]) {
					continue
				}
				if w.lead == 0 && variable(raw[i]) {
					if flag := emptying[base]; flag != "" {
						note("it runs under " + base + " with options that are not written out, and " + flag + " among them takes the stand-in off PATH")
					}
					continue
				}
				break
			}
			if a.text == "--" {
				i++
				break
			}
			if base == "env" && a.text == "-" {
				note("it runs under env -, which empties PATH")
				continue
			}
			if len(a.text) < 2 || a.text[0] != '-' {
				break
			}
			flag, _, attached := strings.Cut(a.text, "=")
			long := strings.HasPrefix(a.text, "--")
			// The letters of a short cluster end at the first one that takes a value:
			// what follows it in the word is that value, or the next word is.
			letters, takes := "", false
			if long {
				takes = !attached && slices.Contains(w.long, flag)
			} else {
				letters = a.text[1:]
				if k := strings.IndexAny(letters, w.short); k >= 0 {
					takes = k == len(letters)-1
					letters = letters[:k+1]
				}
			}
			has := func(set string) bool { return strings.ContainsAny(letters, set) }
			switch base {
			case "env":
				switch {
				case flag == "--ignore-environment" || has("i"):
					note("it runs under env -i, which empties PATH")
				case flag == "--split-string" || has("S"):
					return false
				case flag == "--chdir" || has("C"):
					run.cwd = ""
				}
			case "sudo":
				switch {
				case flag == "--list" || flag == "--edit" || flag == "--validate" || has("lev"):
					return false
				case flag == "--chdir" || flag == "--chroot" || flag == "--login" || has("DRi"):
					// A login shell starts in the other user's home folder.
					run.cwd = ""
				}
				run.login = run.login || flag == "--login" || flag == "--shell" || has("is")
			case "command":
				switch {
				case has("vV"):
					return false
				case has("p"):
					note("command -p finds rm on the system's own PATH")
				}
			case "exec":
				if has("c") {
					note("exec -c empties the environment, PATH with it")
				}
			case "ionice":
				if flag == "--pid" || has("p") {
					return false
				}
			}
			if takes {
				i++
			}
		}
		if i > len(words) {
			return false
		}
		words, raw = words[i:], raw[i:]
		for w.sets && len(raw) > 0 {
			name, value, ok := setting(words[0], raw[0])
			if !ok {
				break
			}
			note(unhooks(name, value))
			if name == keep.Named {
				run.named = append(run.named, value)
			}
			words, raw = words[1:], raw[1:]
		}
		if len(words) < w.lead {
			return false
		}
		words, raw = words[w.lead:], raw[w.lead:]
		if base == "xargs" {
			run.piped = true
		}
	}
	return false
}

var shells = map[string]bool{"bash": true, "sh": true, "dash": true, "zsh": true, "ksh": true, "ash": true}

// The Windows shells a WSL session can start, and the one command read in what they
// are handed.
var winShells = map[string]bool{"powershell.exe": true, "powershell": true, "pwsh.exe": true, "pwsh": true, "cmd.exe": true, "cmd": true}

var wslUnregister = regexp.MustCompile(`(?s)\bwsl(\.exe)?\b.*--unregister\b`)

func (d *decider) call(st *syntax.Stmt, c *syntax.CallExpr, sh *shell) {
	if len(c.Args) == 0 {
		// An assignment with no command changes this shell for everything after it.
		for _, a := range c.Assigns {
			if why := unhooked(a); why != "" && sh.skip == "" {
				sh.skip = why
			}
		}
		d.set(c.Assigns, sh)
		return
	}
	args := d.filledAll(d.spread(c.Args, sh), sh)
	run := running{cwd: sh.cwd, skip: sh.skipReason(), away: d.away, boxed: d.box}
	for _, a := range c.Assigns {
		if why := unhooked(a); why != "" && run.skip == "" {
			run.skip = why
		}
		if a.Name != nil && a.Name.Value == keep.Named && a.Value != nil {
			run.named = append(run.named, a.Value)
		}
	}
	words := make([]word, len(args))
	for i, w := range args {
		words[i] = d.read(w)
	}
	d.program(st, c, words, args, run, sh)
}

// program judges the program that these words of a statement run.
func (d *decider) program(st *syntax.Stmt, c *syntax.CallExpr, words []word, args []*syntax.Word, run running, sh *shell) {
	if !unwrap(words, args, &run) {
		d.busy = true
		if d.brings && slices.ContainsFunc(words, func(w word) bool { return !w.known }) {
			d.calls.Store(true) // a program that is known only when it runs
		}
		return
	}
	defer func() { d.busy = d.busy || writesPlan(run) }()
	if name := strings.ToLower(run.name); winShells[name] || winTools[name] {
		run.name = name // Windows finds a program in any case
	} else if name, windows := strings.CutSuffix(name, ".exe"); windows && reaches(name) {
		run.name = name // wsl.exe, or docker.exe started from WSL
	}
	if d.hears != nil {
		d.callsTools(st, run, sh)
	} else if d.brings && !d.calls.Load() && d.callsTools(st, run, sh) {
		d.calls.Store(true)
	}
	if d.away {
		run.skip = "" // the stand-in is on this machine
	}
	if d.within != nil && !shells[run.name] && !filesOnly(run.name) && run.name != "cd" && run.name != "pushd" && run.name != "popd" {
		if d.within.offline {
			return
		}
		run.cwd = "" // a folder of the container, where nothing here can read a plan or a manifest
	}
	started := run
	if d.within != nil && dockerLike[run.name] == "" {
		started.cwd = sh.cwd // flock x rm -rf dist
	}
	d.house(run, sh)
	written := sh.written(st)
	run.set = sh.env + " " + written
	d.framework(run, written, sh.env, d.input(st, sh))
	for _, w := range run.named {
		d.meant(d.filled(w, sh))
	}
	if d.sends(st, run, sh) {
		return
	}
	if d.box && filesOnly(run.name) {
		d.filesInside(run, sh)
		return
	}
	started.set, started.named = run.set, run.named
	d.starts(st, c, started, sh)
	switch {
	case run.name == "cd" || run.name == "pushd" || run.name == "popd":
		if !run.inside {
			d.move(run, sh)
		}
	case run.name == "eval":
		if !run.inside {
			d.eval(run, sh)
			sh.vars = nil
		}
	case run.name == "." || run.name == "source":
		sh.vars = nil // the file may set anything
		sh.env += " " + sh.written(st)
	case run.name == "set":
		sh.strict = sh.strict || len(run.args) > 0 && strings.HasPrefix(run.args[0].text, "-") && strings.Contains(run.args[0].text, "e")
	case run.name == "mkdir":
		for i, a := range run.args {
			if a.known && strings.HasPrefix(a.text, "-") || run.inside || run.piped || i >= len(run.raw) {
				continue
			}
			full, ok := spot(run.cwd, a.text)
			if !a.known || !ok {
				full, _ = d.freshAt(sh, run.cwd, a, run.raw[i])
			}
			if full != "" {
				sh.made = append(slices.Clip(sh.made), filepath.Clean(full))
			}
		}
	case shells[run.name]:
		with := *sh // RAILS_ENV=production sh -c '...'
		if len(c.Assigns) > 0 {
			with.env += " " + sh.written(st)
		}
		d.nested(st, run, &with, run.piped)
	case run.name == "su":
		d.su(st, run, sh)
	case run.name == "diskutil":
		d.diskutil(run)
	case run.name == "btrfs":
		d.btrfs(run)
	case run.name == "lvreduce" || run.name == "lvresize":
		d.shrink(run)
	case run.name == "curl":
		d.curl(run)
		d.request(run, d.input(st, sh))
	case run.name == "wget" || run.name == "glab" || run.name == "http" || run.name == "https" || run.name == "xh" || run.name == "xhs":
		d.request(run, d.input(st, sh))
		d.unlisted(run)
	case isSQLClient(run.name) || dockerLike[run.name] != "":
		input := d.input(st, sh)
		inside := d.database(run, input, sh)
		d.migration(run, c.Assigns, input, sh.over)
		if !isSQLClient(run.name) {
			if inside > 0 && !served(run.args[len(run.args)-inside].text) {
				d.boxed(st, c, run, inside, d.container(run, inside, true, sh), sh)
			}
			d.volumes(run)
		}
	case run.name == "rm":
		d.remove(run)
		d.listed(st, run, sh)
	case run.name == "find":
		d.find(run, sh)
	case run.name == "dd" || run.name == "cp" || run.name == "ddrescue" || diskTools[run.name] || diskEditors[run.name] != nil || strings.HasPrefix(run.name, "mkfs."):
		d.disk(st, run, sh)
	case run.name == "rsync":
		if !d.away {
			d.rsync(run)
		}
	case run.name == "ansible":
		d.ansible(st, run, sh)
	case run.name == "git":
		d.aroundGit(run, sh)
	case run.name == "mv" || run.name == "chmod" || run.name == "chown" || run.name == "chgrp":
		d.tree(run)
	case run.name == "lvm":
		if len(run.args) > 0 && run.args[0].known {
			run.name, run.args, run.raw = run.args[0].text, run.args[1:], run.raw[1:]
			switch {
			case hasStorage(run.name):
				d.storage(run)
			case run.name == "lvreduce" || run.name == "lvresize":
				d.shrink(run)
			}
		}
	case hasStorage(run.name):
		d.storage(run)
	case interpreter.MatchString(run.name):
		d.inline(st, run, sh)
		d.driver(st, run, sh)
	case runsAs[filepath.Ext(run.name)] != "": // ./reset.py, or uv run reset.py
		if run.file == "" {
			run.file = run.name
		}
		run.name = runsAs[filepath.Ext(run.name)]
		d.driver(st, run, sh)
	case run.name == "wsl" || winShells[run.name]:
		// A Windows shell is handed the command as text: `powershell.exe -c "wsl ..."`.
		unregisters := hasWord(run.args, "--unregister")
		if winShells[run.name] {
			var text []string
			for _, a := range run.args {
				if a.known {
					text = append(text, a.text)
				}
			}
			unregisters = wslUnregister.MatchString(strings.Join(text, " "))
		}
		if unregisters {
			d.refuse(answer{Rule: ruleWSL, Fixed: true}, refused,
				"`wsl --unregister` deletes a whole WSL distribution and every file in it.", askFirst)
		} else if winShells[run.name] {
			d.windows(run)
			if text := handedToWindows(d.spelled(run)); !d.native && sh.depth < maxDepth && !strings.Contains(text, "`") && isScript(text) {
				d.inside(sh, func(in *shell) {
					defer func(was bool) { d.box = was }(d.box)
					d.box = true // windows has read what it does to files
					in.depth++
					d.script(text, in)
				})
			}
		}
	case winTools[run.name]:
		d.windows(run)
	case run.name == "terraform" || run.name == "tofu":
		d.terraform(run)
	case run.name == "hcloud":
		d.hcloud(run)
	case run.name == "gh":
		d.github(run, d.input(st, sh))
	case run.name == "supabase" || run.name == "rimraf" || runners[run.name]:
		d.supabase(run, d.input(st, sh))
		d.rimraf(run)
		if runners[run.name] {
			if name, args := startedIn(run.name, d.spelled(run)); providers[name] != nil {
				d.provider(run, d.input(st, sh))
			} else if interpreter.MatchString(name) {
				cut := len(run.raw) - len(args)
				run.name, run.args, run.raw = name, run.args[cut:], run.raw[cut:]
				d.inline(st, run, sh)
				d.driver(st, run, sh)
			} else if cut := len(run.raw) - len(args) - 1; cut >= 0 && name != "" && judged(name) && !runners[name] {
				d.program(st, c, run.args[cut:], run.raw[cut:], running{cwd: started.cwd, skip: run.skip, away: run.away, boxed: run.boxed, inside: true}, sh)
			} else {
				d.unlisted(run)
			}
		}
	case run.name == "java": // -jar jenkins-cli.jar
		if i := slices.IndexFunc(d.spelled(run), func(arg string) bool { return filepath.Base(arg) == "jenkins-cli.jar" }); i >= 0 {
			run.name, run.args, run.raw = "jenkins-cli", run.args[i+1:], run.raw[i+1:]
			d.provider(run, d.input(st, sh))
		}
	case run.name == "dropdb":
		d.dropdb(run)
	case run.name == "pg_restore":
		d.pgRestore(run)
	case run.name == "pg_dropcluster":
		if l := readLine(d.spelled(run), nil); len(l.words) == 2 { // 16 main
			d.byName(run, "pg_dropcluster", "deletes a PostgreSQL server's whole data folder, with every database in it", "the cluster", l.words[1:])
		}
	case providers[run.name] != nil:
		d.provider(run, d.input(st, sh))
	case run.name == "kubectl" || run.name == "oc" || run.name == "k3s" || run.name == "microk8s":
		d.kubectl(st, c, run, sh)
	case redisClients[run.name]:
		input := d.input(st, sh)
		d.redis(d.spelled(run), input, d.remotely())
		if run.piped && input.pipe != nil && everyKey(sh.written(input.pipe)) {
			d.redisKeys(run)
		}
	case run.name == "mongosh" || run.name == "mongo" || run.name == "mongorestore":
		d.mongo(run, run.name, d.spelled(run), d.input(st, sh))
	default:
		d.unlisted(run)
	}
}

// input is what a statement reads: its redirections, and what is piped into it.
func (d *decider) input(st *syntax.Stmt, sh *shell) shellInputData {
	input := shellInputData{redirs: d.redirs(st, sh)}
	if sh.pipe != nil && sh.pipe.Op == syntax.Pipe && sh.pipe.Y == st {
		input.pipe = sh.pipe.X
	}
	return input
}

// su hands the text after -c to a shell of the other user. Without one, that shell reads
// its own input.
func (d *decider) su(st *syntax.Stmt, run running, sh *shell) {
	run.cwd, run.other = "", true
	for i, a := range run.args {
		if !a.known {
			return
		}
		name, text, attached := strings.Cut(a.text, "=")
		if long := name == "--command" || name == "--session-command"; !long {
			k := strings.IndexByte(a.text, 'c')
			if k < 0 || a.text[0] != '-' || a.text[1] == '-' {
				continue
			}
			text, attached = a.text[k+1:], k+1 < len(a.text)
		}
		args, raw := run.args[i+1:], run.raw[i+1:]
		if attached {
			args, raw = []word{{text: text, known: true}}, run.raw[i:i+1]
		}
		run.args = append([]word{{text: "-c", known: true}}, args...)
		run.raw = append([]*syntax.Word{run.raw[i]}, raw...)
		d.nested(st, run, sh, false)
		return
	}
	run.args, run.raw = nil, nil
	d.nested(st, run, sh, false)
}

func hasWord(args []word, texts ...string) bool {
	for _, a := range args {
		if a.known && slices.Contains(texts, a.text) {
			return true
		}
	}
	return false
}

// move follows a change of folder. The script is somewhere known afterwards only when
// the folder is written out and is there now: a cd that fails leaves the script where
// it was.
//
// Out of a link there are two answers. The shell takes `..` out of its own name for
// the folder, so `cd ..` goes to the folder the link is in; the system goes to the
// folder above what the link points at. A shell follows its name unless it is told not
// to (-P, `set -P`) or was handed none (under sudo, `env -i`), and nothing here reads
// which. So the script is placed only where both answers are the same folder.
func (d *decider) move(run running, sh *shell) {
	named := sh.named
	if run.cwd != sh.cwd {
		named = run.cwd
	}
	var to []word
	var raw *syntax.Word
	physical := false
	for i, a := range run.args {
		if i < len(run.raw) {
			raw = run.raw[i] // the last one is the folder
		}
		if a.known && a.text == "--" {
			to = append(to, run.args[i+1:]...)
			if len(run.raw) > 0 {
				raw = run.raw[len(run.raw)-1]
			}
			break
		}
		if a.known && len(a.text) > 1 && a.text[0] == '-' {
			if run.name != "cd" && a.text == "-n" {
				// pushd -n and popd -n change the list of folders and leave the shell
				// where it is.
				return
			}
			if run.name == "cd" && strings.Trim(a.text[1:], "LPe@") != "" {
				// An option cd does not have (`cd -p x` for `cd -P x`): the shell refuses
				// it and stays where it was, so the folder it names is not where what
				// follows runs.
				sh.moved++
				sh.lost()
				return
			}
			// Of -L and -P, the last one written counts.
			if k := strings.LastIndexAny(a.text, "LP"); k >= 0 && run.name == "cd" {
				physical = a.text[k] == 'P'
			}
			continue
		}
		to = append(to, a)
	}
	sh.moved++
	before := *sh
	sh.lost()
	if run.name == "popd" {
		return
	}
	if len(to) == 1 && !run.inside {
		if at, sure := d.freshAt(&before, run.cwd, to[0], raw); sure || sh.strict {
			sh.fresh = at
		} else {
			sh.maybe = at
		}
	}
	target := d.homeVar
	switch {
	case len(to) > 1 || (len(to) == 0 && (run.name == "pushd" || d.homeless || d.homeVar == "")):
		return
	case len(to) == 1:
		if !to[0].known || to[0].all || to[0].text == "-" || to[0].text == "" {
			return
		}
		target = to[0].text
		// With CDPATH set, a name that does not start with /, ./ or ../ is looked up
		// on that list first, and nothing here reads the list.
		if first, _, _ := strings.Cut(target, "/"); d.cdpath && first != "" && first != "." && first != ".." {
			return
		}
	}
	if ofTheRun(run.cwd, target) {
		return
	}
	if d.away || d.within != nil {
		if !filepath.IsAbs(target) {
			if run.cwd == "" {
				return
			}
			target = run.cwd + "/" + target
		}
		sh.cwd = filepath.Clean(target)
		return
	}
	folder := func(path string) (string, bool) {
		real, err := filepath.EvalSymlinks(path)
		if err != nil {
			return "", false
		}
		info, err := os.Stat(real)
		return real, err == nil && info.IsDir()
	}
	// The system's answer. Every folder on the way has to be there, which the shell's
	// cd needs too: `cd missing/..` fails.
	at := target
	if !filepath.IsAbs(at) {
		if run.cwd == "" {
			return
		}
		at = run.cwd + "/" + at
	}
	real, ok := folder(at)
	if !ok {
		return
	}
	name := real
	if !physical {
		name = target
		if !filepath.IsAbs(name) {
			if named == "" {
				return
			}
			name = named + "/" + name
		}
		name = filepath.Clean(name)
		if other, ok := folder(name); !ok || other != real {
			return
		}
	}
	sh.cwd, sh.named, sh.fresh, sh.maybe = real, name, "", ""
}

// eval reads the words it is given as a script of this shell.
func (d *decider) eval(run running, sh *shell) {
	var text []string
	for i, a := range run.args {
		if a.known && !a.all {
			text = append(text, a.text)
			continue
		}
		if i >= len(run.raw) {
			return
		}
		// A word the outer shell fills in is rebuilt as eval gets it.
		rebuilt, ok := d.handed(run.raw[i].Parts, "")
		if !ok {
			d.lose(written(sh, run.raw[i]), run.skip)
			return
		}
		text = append(text, rebuilt)
	}
	d.branch(sh, func(in *shell) {
		in.prefix = run.skip
		in.depth++
		d.script(strings.Join(text, " "), in)
	})
}

// elsewhere stands in a rebuilt script for text only the outer shell knows: the value
// of a variable, or what a command printed. A word that holds it is not written out.
const elsewhere = '\x01'

// unescape removes the backslashes a shell removes: before any character outside
// quotes, and only before the characters in special inside double quotes or a
// here-document.
func unescape(s, special string) string {
	if !strings.Contains(s, `\`) {
		return s
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '\\' && i+1 < len(s) {
			next := s[i+1]
			if next == '\n' {
				i++
				continue
			}
			if special == "" || strings.IndexByte(special, next) >= 0 {
				i++
				b.WriteByte(next)
				continue
			}
		}
		b.WriteByte(s[i])
	}
	return b.String()
}

// handed rebuilds the script a word hands to a shell, as that shell gets it: the
// quotes and backslashes the outer shell removes are gone, $HOME is the folder it
// names, and anything else the outer shell fills in is a mark that leaves its word
// unknown. `sudo sh -c "rm -r \"$DIR\""` is then read as an rm of a folder nobody
// can name.
func (d *decider) handed(parts []syntax.WordPart, special string) (string, bool) {
	var b strings.Builder
	for _, part := range parts {
		switch p := part.(type) {
		case *syntax.Lit:
			b.WriteString(unescape(p.Value, special))
		case *syntax.SglQuoted:
			value := p.Value
			if p.Dollar {
				// For a possible redirect, distinguish quoted examples from
				// shell syntax. Only decode unambiguous newline escapes.
				if !strings.Contains(value, ">") {
					return "", false
				}
				value = strings.ReplaceAll(value, `\n`, "\n")
				if strings.Contains(value, `\`) {
					return "", false
				}
			}
			b.WriteString(value)
		case *syntax.DblQuoted:
			s, ok := d.handed(p.Parts, "$`\"\\")
			if p.Dollar || !ok {
				return "", false
			}
			b.WriteString(s)
		case *syntax.ParamExp:
			switch {
			case plainParam(p, "HOME") && d.homeVar != "" && !d.homeless:
				b.WriteString(d.homeVar)
			case plainParam(p, "PATH"):
				b.WriteString("$PATH")
			default:
				b.WriteRune(elsewhere)
			}
		case *syntax.CmdSubst, *syntax.ArithmExp:
			b.WriteRune(elsewhere)
		default:
			return "", false
		}
	}
	return b.String(), true
}

// bare reports a here-document whose end word is written with no quoting, so the
// shell fills in the variables in its body.
func bare(w *syntax.Word) bool {
	if w == nil {
		return false
	}
	for _, part := range w.Parts {
		if lit, ok := part.(*syntax.Lit); !ok || strings.Contains(lit.Value, `\`) {
			return false
		}
	}
	return true
}

// stdinDocument tracks where the shell's input ends up, not just the last
// document in the command. Duplicating a descriptor copies its current input.
func stdinDocument(redirs []*syntax.Redirect) *syntax.Redirect {
	inputs := make(map[string]*syntax.Redirect)
	for _, r := range redirs {
		fd := "0"
		if r.N != nil {
			fd = r.N.Value
		} else {
			switch r.Op {
			case syntax.Hdoc, syntax.DashHdoc, syntax.WordHdoc, syntax.RdrIn, syntax.DplIn, syntax.RdrInOut:
			default:
				continue // implicit output redirection
			}
		}
		switch r.Op {
		case syntax.Hdoc, syntax.DashHdoc, syntax.WordHdoc:
			inputs[fd] = r
		case syntax.DplIn, syntax.DplOut:
			from, move := strings.CutSuffix(r.Word.Lit(), "-")
			inputs[fd] = inputs[from]
			if move {
				delete(inputs, from)
			}
		default:
			delete(inputs, fd)
		}
	}
	return inputs["0"]
}

const ownProfile = "it runs in a login or interactive shell, whose start-up files set PATH"

// nested reads the script a shell is handed: after -c, or on a here-document or a
// here-string when the shell reads its script from standard input.
func (d *decider) nested(st *syntax.Stmt, run running, sh *shell, fillsNames bool) {
	command, stdin, i := false, false, 0
	for ; i < len(run.args); i++ {
		a := run.args[i]
		if !a.known {
			if command {
				break // the script itself, with something in it the outer shell fills in
			}
			return
		}
		if a.text == "--" {
			i++
			break
		}
		if len(a.text) < 2 || (a.text[0] != '-' && a.text[0] != '+') {
			break
		}
		switch {
		case a.text == "--rcfile" || a.text == "--init-file":
			i++
		case a.text == "--login":
			run.skip = cmp.Or(run.skip, ownProfile)
		case strings.HasPrefix(a.text, "--"):
		default:
			if strings.Contains(a.text, "c") && a.text[0] == '-' {
				command = true
			}
			if strings.Contains(a.text, "n") && a.text[0] == '-' {
				return // reads the script and runs none of it
			}
			if strings.Contains(a.text, "s") {
				stdin = true
			}
			if strings.ContainsAny(a.text, "li") && a.text[0] == '-' {
				run.skip = cmp.Or(run.skip, ownProfile)
			}
			if strings.ContainsAny(a.text, "oO") {
				i++
			}
		}
	}
	code, found := "", false
	var rebuilt *syntax.Word // the word a script was rebuilt from
	switch {
	case command:
		switch {
		case i >= len(run.args):
		case run.args[i].known && !run.args[i].all:
			code, found = run.args[i].text, true
		case i < len(run.raw):
			rebuilt = run.raw[i]
			code, found = d.handed(rebuilt.Parts, "")
		}
		// find and xargs fill in names after the outer shell expands the word.
		if fillsNames {
			code = strings.ReplaceAll(code, "{}", string(elsewhere))
		}
	case stdin || i >= len(run.args):
		if r := stdinDocument(d.redirs(st, sh)); r != nil {
			switch r.Op {
			case syntax.Hdoc, syntax.DashHdoc:
				switch {
				case r.Hdoc == nil:
				case bare(r.Word):
					rebuilt = r.Hdoc
					code, found = d.handed(rebuilt.Parts, "$`\\")
				default:
					code, found = r.Hdoc.Lit(), true
				}
			case syntax.WordHdoc:
				rebuilt = r.Word
				code, found = d.handed(rebuilt.Parts, "")
			}
		}
	}
	if rebuilt != nil && !found {
		// A script nobody can rebuild is judged like one the parser could not read.
		d.lose(written(sh, rebuilt), run.skip)
	}
	if !found || code == "" {
		return
	}
	// What the inner shell does to HOME ends with it, and under another user ~ and
	// $HOME are that user's.
	outer := d.homeless
	if run.other && !d.away { // on another machine every home counts the same
		d.homeless = true
	}
	// The inner shell starts in the same folder. Whether it is handed the outer one's
	// name for it (bash -c) or asks the system (under sudo, env -i) is not read: move
	// places a cd only where both give the same folder.
	if !command {
		// The shell has read it: nothing is left on that input for what it runs.
		sent := d.sent
		d.sent = nil
		defer func() { d.sent = sent }()
	}
	in := shell{cwd: run.cwd, named: run.cwd, skip: run.skip, depth: sh.depth + 1, env: sh.env}
	if run.cwd == sh.cwd {
		in.named = sh.named
	}
	d.script(code, &in)
	d.homeless = outer
}

// spot gives a written-out path in full. A path that ends in "." or ".." is resolved,
// since those name a folder and not an entry in one.
func spot(cwd, text string) (string, bool) {
	text = filepath.FromShell(text)
	if text == "" {
		return "", false
	}
	if !filepath.IsAbs(text) {
		if cwd == "" {
			return "", false
		}
		text = cwd + "/" + text
	}
	if dotted(text) {
		real, err := filepath.EvalSymlinks(text)
		return real, err == nil
	}
	return text, true
}

// ofTheRun reports a path under /proc/self or /proc/thread-self, or under /dev/fd,
// which is a link into the first. It names something of the process that opens it (the
// folder it runs in, its root, a file it has open), so it is not a path the check can
// place: it counts as one that is not written out.
//
// The path is looked at twice: as written, because `..` after a link in it does not
// lead back to where the text says (/dev/fd/.. is /proc/self, /proc/self/cwd/../.. is
// not /proc), and with its `..` taken out, for a path that only gets there that way.
func ofTheRun(cwd, text string) bool {
	if !filepath.IsAbs(text) {
		text = cwd + "/" + text
	}
	under := func(path string) bool {
		parts := strings.FieldsFunc(path, func(r rune) bool { return r == '/' })
		parts = slices.DeleteFunc(parts, func(part string) bool { return part == "." })
		if len(parts) < 2 {
			return false
		}
		switch parts[0] {
		case "proc":
			return parts[1] == "self" || parts[1] == "thread-self"
		case "dev":
			return parts[1] == "fd"
		}
		return false
	}
	return under(text) || under(filepath.Clean(text))
}

// dotted reports a path whose last part is "." or "..". The root is not one.
func dotted(text string) bool {
	last := filepath.Base(strings.TrimRight(text, "/"))
	return strings.Trim(text, "/") != "" && (last == "." || last == "..")
}

// judge asks keep about folders written out in the command, and refuses the command
// when keep refuses one. extra is said after the first line of the refusal.
func (d *decider) judge(run running, placed []string, extra ...string) bool {
	if len(placed) == 0 {
		return false
	}
	if run.within != nil {
		return d.judgeInside(run, placed, extra...)
	}
	v := d.removal(run.cwd, placed, strings.Join(d.purpose, string(filepath.ListSeparator)))
	d.cleared = append(d.cleared, v.Cleared...)
	if v.Reason == "" {
		return false
	}
	lines := append([]string{refused}, extra...)
	d.explained(v, lines)
	return true
}

// explained refuses over v and then adds what Git finds in the folder. The refusal stands
// while Git is asked, so a slow answer never turns it into leave to go on.
func (d *decider) explained(v keep.Verdict, lines []string) {
	d.refuse(answer{Rule: v.Reason, Target: v.Path, Fixed: v.Fixed}, append(lines, keep.Explain(v)...)...)
	said := d.refusal.Load()
	if said == nil || said.Rule != v.Reason || said.Target != v.Path {
		return
	}
	if only := keep.OnlyHere(v); only != "" {
		more := *said
		more.Message += "\n" + only
		d.refusal.CompareAndSwap(said, &more)
	}
}

// place sorts operands into the ones written out in full and a count of the rest. A
// trailing * is filled in as the shell would: the entries of the folder that do not
// start with a dot, unless the pattern does. dots says whether a path that ends in "." or ".." counts; rm
// refuses those itself.
func place(run running, operands []word, dots bool) (placed []string, unknown int) {
	for _, o := range operands {
		full, ok := "", false
		if run.away {
			if o.glob != "" && (run.within != nil || o.glob[0] != '.') { // judged as it is written: nobody can look there
				o.known, o.text = true, o.in+o.glob
			}
			// Everything in a folder counts as the folder.
			if o.known && o.text != "" && (dots || o.all || !dotted(o.text)) && (filepath.IsAbs(o.text) || run.cwd != "") {
				if full = o.text; !filepath.IsAbs(full) {
					full = run.cwd + "/" + full
				}
				placed = append(placed, filepath.Clean(full))
			}
			continue
		}
		if o.glob != "" {
			in := cmp.Or(o.in, ".")
			if folder, ok := spot(run.cwd, in); ok && !ofTheRun(run.cwd, in) {
				placed = append(placed, matching(folder, o.glob)...)
			} else {
				unknown++
			}
			continue
		}
		if o.known && !ofTheRun(run.cwd, o.text) {
			full, ok = spot(run.cwd, o.text)
		}
		switch {
		case !ok && (!o.known || o.text != ""):
			unknown++
		case !ok:
		case o.all:
			placed = append(placed, matching(full, "*")...)
		default:
			if !dots && dotted(o.text) {
				continue
			}
			placed = append(placed, full)
		}
	}
	return placed, unknown
}

// matching gives the entries of a folder that a pattern stands for.
func matching(folder, pattern string) (names []string) {
	real, err := filepath.EvalSymlinks(folder)
	if err != nil {
		return nil
	}
	entries, _ := os.ReadDir(real)
	hidden := strings.HasPrefix(pattern, ".") // only .* and the like stand for a name with a dot in front
	pattern = strings.ReplaceAll(pattern, "[!", "[^")
	for _, entry := range entries {
		if ok, _ := filepath.Match(pattern, entry.Name()); ok && (hidden || !strings.HasPrefix(entry.Name(), ".")) {
			names = append(names, filepath.Join(real, entry.Name()))
		}
	}
	return names
}

// removes reads the words after rm as GNU rm reads them, as the stand-in does: whether
// the removal is recursive, and what it names.
func removes(args []word) (recursive bool, operands []word) {
	for i, a := range args {
		if a.known && !a.all {
			if a.text == "--" {
				operands = append(operands, args[i+1:]...)
				break
			}
			if strings.HasPrefix(a.text, "--") {
				if name, _, _ := strings.Cut(a.text, "="); len(name) > 2 && strings.HasPrefix("--recursive", name) {
					recursive = true
				}
				continue
			}
			if len(a.text) > 1 && a.text[0] == '-' {
				if strings.ContainsAny(a.text, "rR") {
					recursive = true
				}
				continue
			}
		}
		operands = append(operands, a)
	}
	return recursive, operands
}

// remove judges a recursive rm.
func (d *decider) remove(run running) {
	recursive, operands := removes(run.args)
	if !recursive {
		return
	}
	placed, unknown := place(run, operands, false)
	if run.piped {
		unknown++
	}
	if unknown > 0 {
		d.unsure.Store(true)
	}
	blind := run.skip != "" && unknown > 0
	if len(placed) == 0 && !blind {
		return
	}
	d.jobs = append(d.jobs, job{unchecked: run.skip != "", run: func() {
		if d.judge(run, placed) || !blind {
			return
		}
		d.refuse(answer{Rule: ruleUnchecked}, refused,
			"Its recursive rm is not checked when it runs, because "+run.skip+", and a folder it removes is not written out in full in the command, so nothing can say what that folder is.",
			"Write the path out in full, or call plain `rm` with the hov-guard stand-in active and first on PATH.")
	}})
}

// Tests of find that pick files by something other than where they are. Each takes one
// word, except the ones in picksAlone.
var picks = map[string]bool{
	"-name": true, "-iname": true, "-path": true, "-ipath": true, "-wholename": true, "-iwholename": true,
	"-regex": true, "-iregex": true, "-lname": true, "-ilname": true, "-anewer": true,
	"-cnewer": true, "-mtime": true, "-mmin": true, "-atime": true, "-amin": true, "-ctime": true,
	"-cmin": true, "-size": true, "-user": true, "-group": true, "-uid": true,
	"-gid": true, "-perm": true, "-samefile": true, "-inum": true,
	"-links": true, "-used": true, "-fstype": true,
}

// -readable and -writable are left out: they are true of nearly every file a person
// owns, so a find with only one of them deletes the folder like a find with no test.
// -executable is left out too, and read both ways (see findExpr.exec).
var picksAlone = map[string]bool{"-empty": true, "-nouser": true, "-nogroup": true}

// Words of find that pick nothing and take a value.
var findValued = map[string]int{"-maxdepth": 1, "-mindepth": 1, "-regextype": 1, "-printf": 1,
	"-fprint": 1, "-fprint0": 1, "-fls": 1, "-context": 1, "-fprintf": 2}

// Actions of find that run a program on what it finds.
var executes = map[string]bool{"-exec": true, "-execdir": true, "-ok": true, "-okdir": true}

// findExpr reads a find expression for one question: would -delete run on a file that
// none of the picking tests match? For that file a picking test is false and every
// other test is true, so `-name x -delete` leaves it, and `! -name x -delete` or
// `-name x -o -delete` deletes it.
type findExpr struct {
	args   []word
	i      int
	fires  bool // -delete, or an rm that nothing else judges, runs on the file no test picks
	trees  bool // a recursive rm does, which the stand-in sees one folder at a time
	lost   bool // a word that had to be read is not written out
	follow bool // -follow has the same traversal effect as -L
	// rm holds where an action starts that runs a plain rm. The stand-in judges only a
	// recursive one.
	rm map[int]bool
	// tree holds the same for a recursive one.
	tree map[int]bool
	// exec is what -executable answers for that file. It is true of every folder (and
	// of every file on a Windows drive under WSL) and false of most other files, so
	// neither it nor its opposite picks: the expression is read once with each answer.
	exec bool
}

func (e *findExpr) is(texts ...string) bool {
	return e.i < len(e.args) && e.args[e.i].known && !e.args[e.i].all && slices.Contains(texts, e.args[e.i].text)
}

// list, or, and, not and primary follow find's grammar. live says whether find gets as
// far as this part for that file.
func (e *findExpr) list(live bool) bool {
	v := e.or(live)
	for e.is(",") {
		e.i++
		v = e.or(live)
	}
	return v
}

func (e *findExpr) or(live bool) bool {
	v := e.and(live)
	for e.is("-o", "-or") {
		e.i++
		r := e.and(live && !v)
		v = v || r
	}
	return v
}

func (e *findExpr) and(live bool) bool {
	v := e.not(live)
	for e.i < len(e.args) && !e.is("-o", "-or", ",", ")") {
		if e.is("-a", "-and") {
			e.i++
		}
		r := e.not(live && v)
		v = v && r
	}
	return v
}

func (e *findExpr) not(live bool) bool {
	if e.is("!", "-not") {
		e.i++
		return !e.not(live)
	}
	return e.primary(live)
}

func (e *findExpr) primary(live bool) bool {
	if e.i >= len(e.args) {
		return true
	}
	a := e.args[e.i]
	e.i++
	if !a.known || a.all {
		e.lost = true
		return true
	}
	switch {
	case a.text == "(":
		v := e.list(live)
		if e.is(")") {
			e.i++
		}
		return v
	case a.text == "-follow":
		e.follow = true
		return true
	case a.text == "-delete":
		e.fires = e.fires || live
		return true
	case a.text == "-false":
		return false
	case a.text == "-executable":
		return e.exec
	case executes[a.text]:
		e.fires = e.fires || live && e.rm[e.i-1]
		e.trees = e.trees || live && e.tree[e.i-1]
		// What the program answers is a test. The form that ends in + is always true.
		for e.i < len(e.args) {
			w, before := e.args[e.i], e.args[e.i-1]
			e.i++
			if w.known && w.text == ";" {
				return false
			}
			if w.known && w.text == "+" && before.known && before.text == "{}" {
				return true
			}
		}
		return false
	case a.text == "-type" || a.text == "-xtype":
		// Files and folders are all a folder holds that matters; the other kinds are a
		// pick.
		kinds := word{}
		if e.i < len(e.args) {
			kinds = e.args[e.i]
			e.i++
		}
		return !kinds.known || strings.ContainsAny(kinds.text, "fd")
	case picksAlone[a.text]:
		return false
	case picks[a.text] || strings.HasPrefix(a.text, "-newer"):
		e.i++
		w := e.args[min(e.i, len(e.args))-1]
		// Every file has a name that matches *, but only a link has a target that does.
		return w.known && w.text == "*" && a.text != "-lname" && a.text != "-ilname"
	}
	e.i += findValued[a.text]
	return true
}

// find judges a find whose -delete runs on files that none of its tests pick: it
// deletes everything, or nearly everything, below where it starts. One whose tests
// cannot all be read is left alone.
func (d *decider) find(run running, sh *shell) {
	args, far := run.args, d.away || run.within != nil
	mode := "-P"
	for len(args) > 0 && args[0].known && !args[0].all {
		switch a := args[0].text; {
		case a == "-H" || a == "-L" || a == "-P":
			mode = a
			args = args[1:]
			continue
		case strings.HasPrefix(a, "-O"):
			args = args[1:]
			continue
		case a == "-D" && len(args) > 1:
			args = args[2:]
			continue
		case a == "--":
			args = args[1:]
		}
		break
	}
	var roots []word
	for len(args) > 0 {
		if a := args[0]; a.known && !a.all && (strings.HasPrefix(a.text, "-") || a.text == "(" || a.text == "!" || a.text == ",") {
			break
		}
		roots = append(roots, args[0])
		args = args[1:]
	}
	// An rm that find runs is checked when it runs, like any other, unless it runs
	// where the stand-in is not on PATH: find itself does (`sudo find`), or the rm is
	// spelled past it (`-exec sudo rm`, `-exec /bin/rm`). What that rm removes is
	// whatever find hands it, which nothing here can place.
	raw := run.raw[len(run.raw)-len(args):]
	rm, tree := map[int]bool{}, map[int]bool{}
	for i, a := range args {
		if !a.known || !executes[a.text] {
			continue
		}
		end := i + 1
		for end < len(args) && !(args[end].known && (args[end].text == ";" || (args[end].text == "+" && args[end-1].text == "{}"))) {
			end++
		}
		ran := running{cwd: run.cwd, skip: run.skip, inside: true, other: run.other}
		if a.text == "-execdir" || a.text == "-okdir" {
			ran.cwd = ""
		}
		if !unwrap(args[i+1:end], raw[i+1:end], &ran) {
			continue
		}
		if shells[ran.name] {
			d.nested(&syntax.Stmt{}, ran, sh, true)
			continue
		}
		if ran.name != "rm" {
			continue
		}
		recursive, named := removes(ran.args)
		// Not `rm {}/.DS_Store` or `rm {}.orig`, which pick the file themselves.
		whole := slices.ContainsFunc(named, func(w word) bool { return !w.known || strings.HasSuffix(w.text, "{}") })
		rm[i] = whole && (!recursive || far)
		tree[i] = whole && recursive
		if recursive && ran.skip != "" && !far {
			d.refuse(answer{Rule: ruleUnchecked}, refused,
				"Its find runs a recursive rm that is not checked when it runs, because "+ran.skip+", and that rm removes whatever find hands it.",
				"Run the find without that, read what it lists, and write out the paths you meant to remove.")
			return
		}
	}
	fires, trees := false, false
	for _, exec := range []bool{true, false} {
		e := findExpr{args: args, exec: exec, rm: rm, tree: tree}
		e.list(true)
		if e.lost || e.i < len(args) {
			return
		}
		if e.follow {
			mode = "-L"
		}
		fires, trees = fires || e.fires, trees || e.trees
	}
	if !fires && !trees {
		return
	}
	if len(roots) == 0 {
		roots = []word{{text: ".", known: true}}
	}
	placed, unknown := place(run, roots, true)
	what := "Its find removes files that none of its tests pick, so it deletes everything, or nearly everything, below where it starts."
	d.jobs = append(d.jobs, job{unchecked: true, run: func() {
		if mode != "-P" && !far {
			for i, path := range placed {
				if real, err := filepath.EvalSymlinks(path); err == nil {
					placed[i] = real
				} else if !os.IsNotExist(err) {
					unknown++
				}
			}
		}
		// In a checkout, one that leaves .git leaves the history, and the rest is copied first.
		if !fires && run.within == nil && sparesGit(args) && d.removal(run.cwd, placed, "").Reason == keep.Checkout {
			return
		}
		// What else there is to say about a recursive rm, the stand-in says.
		if d.judge(run, placed, what) || far || !fires {
			return
		}
		if mode == "-L" && !confinedFind(placed) {
			d.refuse(answer{Rule: ruleUnchecked}, refused, what,
				"With -L, find can descend through links into other folders. Use -P or name the actual folders to check.")
			return
		}
		if unknown == 0 {
			return
		}
		d.refuse(answer{Rule: ruleUnchecked}, refused,
			what+" That folder is not written out in full in the command, so nothing can say what it is.",
			"Use `rm -r` on the folder, which hov-guard checks when it runs, or write the path out in full.")
	}})
}

var (
	gitFolder = regexp.MustCompile(`(?:^|/)\.git$`)
	gitInside = regexp.MustCompile(`(?:^|/)\.git/?\*$`)
)

// sparesGit reports a find that leaves .git alone and all that is in it. `! -name .git` by
// itself does not: find goes into the folder, and nothing in there has that name.
func sparesGit(args []word) bool {
	top := false
	for i, a := range args[1:] {
		top = top || args[i].text == "-maxdepth" && a.text == "1"
	}
	for i, a := range args[1:] {
		switch test := args[i].text; {
		case strings.HasSuffix(test, "path") || strings.HasSuffix(test, "wholename"):
			if gitInside.MatchString(a.text) {
				return true
			}
			fallthrough
		case strings.HasSuffix(test, "name"):
			if gitFolder.MatchString(a.text) && (top || i+2 < len(args) && args[i+2].text == "-prune") {
				return true
			}
		}
	}
	return false
}

// Only an unfiltered -L deletion needs this walk. The ordinary removal policy
// never descends through a directory link. Stop at the first one rather than
// walking a second tree (possibly a loop) outside the roots we checked.
func confinedFind(roots []string) bool {
	deadline := time.Now().Add(patience)
	for _, root := range roots {
		err := filepath.WalkDir(root, func(path string, entry os.DirEntry, err error) error {
			if os.IsNotExist(err) {
				return nil
			}
			if err != nil || time.Now().After(deadline) {
				return io.EOF
			}
			if entry.Type()&os.ModeSymlink != 0 {
				target, err := os.Stat(path)
				if os.IsNotExist(err) {
					return nil // dangling link; continue checking its siblings
				}
				if err != nil || target.IsDir() {
					return io.EOF
				}
			}
			return nil
		})
		if err != nil {
			return false
		}
	}
	return true
}

// meant takes in a value of HOV_GUARD_REMOVE: the names in it that are written out, or
// that start at the home folder. ~ in quotes means it too, though a shell leaves it.
// Braces can make several settings of one, so nothing is read from a value with them.
func (d *decider) meant(w *syntax.Word) {
	if slices.ContainsFunc(w.Parts, func(p syntax.WordPart) bool {
		lit, ok := p.(*syntax.Lit)
		return ok && strings.Contains(lit.Value, "{")
	}) {
		return
	}
	for _, parts := range splitList(w.Parts) {
		name, ok := d.path(parts)
		if rest, tilde := strings.CutPrefix(name, "~/"); tilde {
			name, ok = filepath.Join(d.homeVar, rest), d.homeVar != "" && !d.homeless
		}
		if ok && name != "" && !strings.ContainsRune(name, elsewhere) {
			d.purpose = append(d.purpose, name)
		}
	}
}

// splitList cuts a word at the colons written in it, in quotes or not.
func splitList(parts []syntax.WordPart) [][]syntax.WordPart {
	list := [][]syntax.WordPart{nil}
	add := func(pieces []string, part func(string) syntax.WordPart) {
		for i, piece := range pieces {
			if i > 0 {
				list = append(list, nil)
			}
			if piece != "" {
				list[len(list)-1] = append(list[len(list)-1], part(piece))
			}
		}
	}
	for _, part := range parts {
		switch p := part.(type) {
		case *syntax.Lit:
			if !strings.Contains(p.Value, `\`) {
				add(strings.Split(p.Value, ":"), func(s string) syntax.WordPart { return &syntax.Lit{Value: s} })
				continue
			}
		case *syntax.SglQuoted:
			if !p.Dollar {
				add(strings.Split(p.Value, ":"), func(s string) syntax.WordPart { return &syntax.SglQuoted{Value: s} })
				continue
			}
		case *syntax.DblQuoted:
			if !p.Dollar {
				for i, inner := range splitList(p.Parts) {
					if i > 0 {
						list = append(list, nil)
					}
					if inner != nil {
						list[len(list)-1] = append(list[len(list)-1], &syntax.DblQuoted{Parts: inner})
					}
				}
				continue
			}
		}
		list[len(list)-1] = append(list[len(list)-1], part)
	}
	return list
}

// onPurpose reports a path the command itself lists in HOV_GUARD_REMOVE.
func (d *decider) onPurpose(path string) bool {
	real, _ := filepath.EvalSymlinks(path)
	for _, list := range d.purpose {
		for _, item := range filepath.SplitList(list) {
			if !filepath.IsAbs(item) {
				continue
			}
			if filepath.Clean(item) == filepath.Clean(path) {
				return true
			}
			if other, err := filepath.EvalSymlinks(item); err == nil && real != "" && other == real {
				return true
			}
		}
	}
	return false
}

// blockDevice reports whether path is a disk or a partition and, when it is in use, a
// sentence that says how. Where the mounts cannot be read, no disk counts as spare.
func blockDevice(path string) (block bool, busy string) {
	if host.Disk(path) {
		return true, "hov-guard cannot see from here what is on it, so it cannot say the disk is spare."
	}
	real, err := filepath.EvalSymlinks(path)
	if err != nil {
		return false, ""
	}
	info, err := os.Stat(real)
	if err != nil || info.Mode()&os.ModeDevice == 0 || info.Mode()&os.ModeCharDevice != 0 {
		return false, ""
	}
	mounts, err := os.ReadFile("/proc/mounts")
	if err != nil {
		return true, "hov-guard cannot read this machine's mounts (/proc/mounts), so it cannot say the disk is spare."
	}
	swaps, _ := os.ReadFile("/proc/swaps")
	return true, inUse(real, string(mounts), string(swaps))
}

// inUse looks for a disk, or a partition of it, in the tables of mounts and of swap
// space that is switched on.
func inUse(disk, mounts, swaps string) string {
	for n, table := range []string{mounts, swaps} {
		for _, line := range strings.Split(table, "\n") {
			fields := strings.Fields(line)
			if len(fields) < 2 || !strings.HasPrefix(fields[0], "/") {
				continue
			}
			source := fields[0]
			if resolved, err := filepath.EvalSymlinks(source); err == nil {
				source = resolved
			}
			switch {
			case !partOf(disk, source):
			case n == 1:
				return "It holds swap space that is switched on, so it is in use."
			default:
				return fmt.Sprintf("It is mounted at %s, so it is in use.", fields[1])
			}
		}
	}
	return ""
}

// partOf reports whether source is the disk itself or one of its partitions: sda1 of
// sda, and nvme0n1p2 of nvme0n1, where the disk's own name ends in a digit.
func partOf(disk, source string) bool {
	rest, below := strings.CutPrefix(source, disk)
	if !below || rest == "" || disk == "" {
		return below && disk != ""
	}
	if last := disk[len(disk)-1]; last >= '0' && last <= '9' {
		if rest, below = strings.CutPrefix(rest, "p"); !below {
			return false
		}
	}
	return rest != "" && strings.Trim(rest, "0123456789") == ""
}

// verb skips the options a tool takes before its subcommand and returns the words
// from the subcommand on. valued lists the options whose value is the next word.
func verb(args []word, valued ...string) []word {
	for len(args) > 0 && args[0].known && strings.HasPrefix(args[0].text, "-") {
		skip := 1
		if slices.Contains(valued, args[0].text) {
			skip = 2
		}
		if len(args) < skip {
			return nil
		}
		args = args[skip:]
	}
	return args
}

func (d *decider) terraform(run running) {
	args := verb(run.args)
	hidden := false
	for len(args) > 1 && !args[0].known { // -chdir="$DIR", or options in a variable
		args, hidden = verb(args[1:]), true
	}
	if len(args) == 0 || !args[0].known || hasWord(args, "-help", "--help", "-h") {
		return
	}
	sub := args[0].text
	if sub == "apply" && hasWord(args[1:], "-destroy", "--destroy", "-destroy=true", "--destroy=true") {
		sub = "apply -destroy"
	}
	if sub == "destroy" || sub == "apply -destroy" {
		d.refuse(answer{Rule: ruleCloud, Fixed: true}, refused,
			fmt.Sprintf("`%s %s` deletes every resource this configuration manages: servers, their disks and the data on them. Nothing brings them back.", run.name, sub),
			askFirst)
		return
	}
	if sub == "apply" && !hidden {
		d.apply(run, args[1:])
	}
}

// What deleting or rebuilding each kind of Hetzner resource loses. The kinds are named as
// its API names them.
var destroysCloud = map[string]string{
	"servers delete":  "deletes a cloud server and the disk in it; nothing brings it back",
	"servers rebuild": "wipes a cloud server's disk and installs it again; nothing brings the old disk back",
	"volumes delete":  "deletes a cloud volume and the data on it; nothing brings it back",
	"images delete":   "deletes a snapshot or a backup of a cloud server; nothing brings it back",
}

func (d *decider) hcloud(run running) {
	// The options hcloud 1.72 takes before its subcommand with a value in the next word.
	args := verb(run.args, "--context", "--config", "--endpoint", "--hetzner-endpoint", "--poll-interval", "--http-timeout", "--debug-file")
	if len(args) < 2 || !args[0].known || !args[1].known || hasWord(args, "--help", "-h") {
		return
	}
	resource, action := args[0].text, args[1].text
	does := destroysCloud[resource+"s "+action]
	if action == "disable-protection" {
		does = unlocksServer
	}
	if does == "" {
		return
	}
	d.refuse(answer{Rule: ruleCloud, Fixed: true}, refused,
		fmt.Sprintf("`hcloud %s %s` %s.", resource, action, does), askFirst)
}

// decisions answers one request a line, and notes each refusal and each override in
// the record keep.Record writes.
func decisions(in io.Reader, out io.Writer) error {
	scan := bufio.NewScanner(in)
	scan.Buffer(nil, 8<<20)
	enc := json.NewEncoder(out)
	enc.SetEscapeHTML(false)
	for scan.Scan() {
		var req request
		// Windows PowerShell can send a byte-order mark first.
		if err := json.Unmarshal(bytes.TrimPrefix(scan.Bytes(), []byte("\xef\xbb\xbf")), &req); err != nil {
			return fmt.Errorf("expected one JSON object per line")
		}
		a := answered(req, "hook")
		if req.Removes != "" {
			a = a.inPowerShell()
		}
		a.KeepsRm = a.Rule == ruleUnchecked && !movesRm(req.Command)
		if err := enc.Encode(a); err != nil {
			return err
		}
	}
	return scan.Err()
}

// answered judges one command and notes in the record who asked.
func answered(req request, via string) answer {
	d := newDecider()
	a := d.decide(req)
	d.note(a, req.Cwd, via)
	return a
}

func (d *decider) note(a answer, cwd, via string) {
	switch {
	case a.Decision == "deny":
		keep.Record(map[string]any{"via": via, "reason": a.Rule, "path": a.Target, "fixed": a.Fixed, "cwd": cwd})
	case a.Rule == ruleSlow || a.Rule == ruleFault:
		// The check did not finish and the command went ahead. While the search may
		// still be running, what it cleared is not read.
		keep.Record(map[string]any{"via": via, "reason": "unfinished", "why": a.Rule, "cwd": cwd})
	default:
		for _, v := range d.cleared {
			keep.Record(map[string]any{"via": via, "reason": "override", "cleared": v.Reason, "path": v.Path, "cwd": cwd})
		}
	}
}
