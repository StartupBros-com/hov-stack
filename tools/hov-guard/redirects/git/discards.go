package git

import (
	"strings"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// call is one git command line: the options before the command, the command, the rest.
type call struct {
	global  []string
	command string
	rest    []string
	env     []string      // set for the questions put to git, not for the call itself
	limit   time.Duration // for one of those questions, when it is not checking
}

// Options before the command whose value is the next word.
var valued = words("-C -c --git-dir --work-tree --namespace --config-env --super-prefix --attr-source --list-cmds")

// own holds git's own commands that agents run most. Git ignores an alias with the name
// of one of its commands, so these are never looked up; any other name costs one lookup.
var own = words(`add am apply archive bisect blame branch cat-file check-ignore checkout checkout-index
	cherry cherry-pick clean clone commit commit-tree config count-objects describe diff diff-files
	diff-index diff-tree fetch for-each-ref format-patch fsck gc grep hash-object help init log
	ls-files ls-remote ls-tree merge merge-base merge-tree mv name-rev notes prune pull push range-diff
	read-tree rebase reflog remote reset restore rev-list rev-parse revert rm shortlog show show-ref
	sparse-checkout stash status submodule switch symbolic-ref tag update-index update-ref var
	version worktree write-tree`)

func words(list string) map[string]bool {
	m := map[string]bool{}
	for _, word := range strings.Fields(list) {
		m[word] = true
	}
	return m
}

func read(args []string) call {
	for i := 0; i < len(args); i++ {
		if valued[args[i]] {
			i++
		} else if !strings.HasPrefix(args[i], "-") {
			return call{global: args[:i:i], command: args[i], rest: args[i+1:]}
		}
	}
	return call{global: args}
}

// discards reports a call that can throw away changes no commit holds. ignored says
// that ignored files can go too, and tree names the worktree when it is not the one the
// call runs in. It leans towards yes: a copy that was not needed costs a fraction of a
// second, and a copy missed can cost the work.
func (c call) discards() (loses, ignored bool, tree string) {
	switch c.command {
	case "reset":
		o := options(c.rest, "")
		return o.has("--hard") || o.has("--merge"), false, ""
	case "checkout":
		return c.checkout(), false, ""
	case "switch":
		o := options(c.rest, "cC")
		return o.short['f'] || o.has("--force") || o.has("--discard-changes") || o.short['m'] || o.has("--merge"), false, ""
	case "restore":
		o := options(c.rest, "sU")
		staged := o.short['S'] || o.has("--staged")
		return !staged || o.short['W'] || o.has("--worktree"), false, ""
	case "clean":
		o := options(c.rest, "e", "--exclude")
		return !o.dry, o.short['x'] || o.short['X'], ""
	case "rm", "mv":
		o := options(c.rest, "")
		return (o.short['f'] || o.has("--force")) && !o.has("--cached") && !o.short['n'] && !o.has("--dry-run"), false, ""
	case "apply": // git diff | git apply -R
		o := options(c.rest, "pC")
		return (o.short['R'] || o.has("--reverse")) && !o.has("--check") && !o.has("--cached"), false, ""
	case "merge", "rebase", "cherry-pick", "revert", "am":
		o := options(c.rest, "")
		return o.has("--abort") || o.has("--skip"), false, ""
	case "read-tree":
		return options(c.rest, "").has("--reset"), false, ""
	case "checkout-index":
		o := options(c.rest, "")
		return o.short['f'] || o.has("--force"), false, ""
	case "worktree":
		// An ignored file goes with its worktree, and git asks for no --force for it.
		if len(c.rest) > 1 && c.rest[0] == "remove" {
			if o := options(c.rest[1:], ""); len(o.operands) == 1 {
				return true, true, o.operands[0]
			}
		}
	}
	return false, false, ""
}

// checkout is two commands in one: moving to a branch keeps changes, and taking paths
// from the index or a commit overwrites them.
func (c call) checkout() bool {
	o := options(c.rest, "bB")
	switch {
	case o.short['f'] || o.has("--force") || o.short['m'] || o.has("--merge"):
		return true
	case o.short['b'] || o.short['B'] || o.has("--orphan"):
		return false
	case o.ended || len(o.operands) > 1 || o.short['p'] || o.has("--patch") || o.has("--pathspec-from-file"):
		return true
	case len(o.operands) == 0:
		return false
	}
	// One word: a branch, or a path to put back. Where the worktree is named apart from
	// the folder the call runs in, the path may be in either.
	word := o.operands[0]
	if strings.HasPrefix(word, ":") || strings.ContainsAny(word, "*?[") || c.elsewhere() {
		return true
	}
	if !filepath.IsAbs(word) {
		word = filepath.Join(c.folder(), word)
	}
	_, err := os.Lstat(word)
	return err == nil
}

func (c call) elsewhere() bool {
	for _, arg := range c.global {
		if strings.HasPrefix(arg, "--git-dir") || strings.HasPrefix(arg, "--work-tree") {
			return true
		}
	}
	return os.Getenv("GIT_DIR") != "" || os.Getenv("GIT_WORK_TREE") != ""
}

// folder is where the call runs, after every -C.
func (c call) folder() string {
	at := "."
	for i, arg := range c.global {
		if arg != "-C" || i+1 == len(c.global) {
			continue
		}
		if next := c.global[i+1]; filepath.IsAbs(next) {
			at = next
		} else {
			at = filepath.Join(at, next)
		}
	}
	return at
}

type parsed struct {
	long     []string
	short    map[byte]bool
	operands []string
	ended    bool // "--" with a word after it
	forced   int  // how many times -f or --force is there
	dry      bool // -n or --dry-run, unless a later --no-dry-run takes it back
}

// options reads the words after a command. In a bundle such as -fq, a letter in taking
// is given the rest of the bundle, or the next word, as its value; the next word is also
// the value of a long option in valued that has none joined to it.
func options(args []string, taking string, valued ...string) parsed {
	o := parsed{short: map[byte]bool{}}
	for i := 0; i < len(args); i++ {
		arg := args[i]
		switch {
		case arg == "--":
			o.operands = append(o.operands, args[i+1:]...)
			o.ended = i+1 < len(args)
			return o
		case strings.HasPrefix(arg, "--"):
			name, _, joined := strings.Cut(arg, "=")
			o.long = append(o.long, name)
			if len(name) > 2 && strings.HasPrefix("--force", name) {
				o.forced++
			}
			if len(name) > 2 && strings.HasPrefix("--dry-run", name) {
				o.dry = true
			} else if len(name) > 5 && strings.HasPrefix("--no-dry-run", name) {
				o.dry = false
			}
			for _, long := range valued {
				if !joined && len(name) > 2 && strings.HasPrefix(long, name) {
					i++
					break
				}
			}
		case len(arg) > 1 && arg[0] == '-':
			for at := 1; at < len(arg); at++ {
				o.short[arg[at]] = true
				o.dry = o.dry || arg[at] == 'n'
				if arg[at] == 'f' {
					o.forced++
				}
				if strings.IndexByte(taking, arg[at]) >= 0 {
					if at == len(arg)-1 {
						i++
					}
					break
				}
			}
		default:
			o.operands = append(o.operands, arg)
		}
	}
	return o
}

// has reports a long option, given in full or shortened as git allows.
func (o parsed) has(name string) bool {
	for _, given := range o.long {
		if len(given) > 2 && strings.HasPrefix(name, given) {
			return true
		}
	}
	return false
}
