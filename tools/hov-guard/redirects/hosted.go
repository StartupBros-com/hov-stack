package main

import (
	"fmt"
	"path"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

const (
	unchanged = "hov-guard refused this command before it ran. Nothing was changed."
	unsent    = "hov-guard refused this command before it ran. Nothing was sent."
	// The runbook that ships with this repository: it checks what is pending, tries it
	// out, and leaves the write to a token the operator hands over.
	runbook = "`~/.claude/scripts/migration-apply.sh --app <name>`"
)

// aim is what a supabase command is pointed at.
type aim struct {
	words     []string // what is left without options: the command, then its operands
	remote    bool     // a hosted project is named
	here      bool     // the local database is named
	dry       bool
	recursive bool
}

// hosted refuses what a Supabase command would delete or overwrite in a hosted project.
// The local database is rebuilt from the repository, so nothing here is about it.
func (d *decider) hosted(run running, t aim, input shellInputData) {
	if len(t.words) < 2 || t.dry {
		return
	}
	verb, operands := t.words[0]+" "+t.words[1], t.words[2:]
	refuse := func(first string, lines ...string) {
		d.refuse(answer{Rule: ruleDatabase, Fixed: true}, append([]string{first}, append(lines, askFirst)...)...)
	}
	// named refuses unless the command names each one it deletes a second time.
	named := func(does, what string) {
		if !d.onlyAsked(run, operands) {
			d.refuse(answer{Rule: ruleDatabase}, refused, "`supabase "+verb+"` "+does,
				keep.Meant("write its name out: %s=<%s> supabase %s <%s>.", keep.Named, what, verb, what))
		}
	}
	switch verb {
	case "db reset":
		if t.remote {
			refuse(refused, "`supabase db reset` on a hosted database drops everything in it and rebuilds only what the migrations hold. For the local database, leave out --linked, --remote, --project-ref and --db-url.")
		}
	case "projects delete":
		refuse(refused, "`supabase projects delete` deletes a hosted project with its database, files and logins.")
	case "migration down":
		if t.remote {
			refuse(refused, "`supabase migration down` on a hosted database drops what those migrations made, with the data in it.")
		}
	case "db push":
		if !t.here && !d.plugin {
			refuse(unchanged, "`supabase db push` runs every pending migration of this checkout on the hosted database, merged or not. `--dry-run` shows which, and `--local` runs them here.",
				"To apply merged migrations, use "+runbook+".")
		}
	case "db query":
		if t.remote {
			d.statement(sqlLoss(strings.Join(append(operands, input.text()), "\n;"), "psql", true))
		}
	case "storage rm":
		switch {
		case t.here:
		case t.recursive:
			refuse(refused, "`supabase storage rm -r` deletes every file below a folder of a hosted bucket.")
		default:
			for i := range operands {
				operands[i] = strings.TrimPrefix(operands[i], "ss:") // a list of names is cut at each colon
			}
			named("deletes files of a hosted bucket, which a backup of the database leaves out.", "path")
		}
	case "config push":
		refuse(unchanged, "`supabase config push` overwrites a hosted project's settings, logins included, with the ones in config.toml, and nothing records the old ones.")
	case "branches delete":
		named("deletes a hosted branch with its database.", "branch")
	case "secrets unset":
		named("deletes a secret of a hosted project, and nothing can read it back.", "secret")
	}
}

var (
	migrationFile = regexp.MustCompile(`(?:^|/)supabase/migrations/`)
	localHost     = regexp.MustCompile(`^(?:-h|--host=)?(?:localhost|127\.0\.0\.1|::1)$|(?:^|\s)host(?:addr)?=(?:localhost|127\.0\.0\.1|::1)(?:\s|$)`)
)

// overMigrations reports a loop over the files of supabase/migrations/.
func (sh *shell) overMigrations(loop *syntax.ForClause) bool {
	it, ok := loop.Loop.(*syntax.WordIter)
	return ok && slices.ContainsFunc(it.Items, func(item *syntax.Word) bool {
		text := written(sh, item)
		return strings.Contains(text, "supabase/migrations/") || strings.HasSuffix(text, ".sql") && migrationFile.MatchString(path.Join(sh.cwd, text))
	})
}

// readFrom gives the files a command's standard input comes from: the target of a <, or
// the words of the command in front of the pipe.
func (d *decider) readFrom(input shellInputData) (files []string) {
	var words []*syntax.Word
	for _, r := range input.redirs {
		if r.Op == syntax.RdrIn {
			words = append(words, r.Word)
		}
	}
	if input.pipe != nil {
		if from, ok := input.pipe.Cmd.(*syntax.CallExpr); ok {
			words = append(words, from.Args...)
		}
	}
	for _, w := range words {
		text, _ := d.handed(unslashed(w.Parts), "")
		files = append(files, text)
	}
	return files
}

// migration refuses a migration file handed to psql, unless the command writes out an
// address on this machine: the address is mostly in a variable, and the file then runs
// on a hosted database with nothing in its migration history. In a loop over the
// migrations, a file whose name is in a variable is one of them.
func (d *decider) migration(run running, set []*syntax.Assign, input shellInputData, over bool) {
	if run.name != "psql" || d.plugin {
		return
	}
	args := d.spelled(run)
	for _, a := range set {
		if a.Name.Value == "PGHOST" && a.Value != nil {
			host, _ := d.handed(a.Value.Parts, "")
			args = append(args, "host="+host)
		}
	}
	if !d.remotely() && slices.ContainsFunc(args, func(arg string) bool {
		return localHost.MatchString(arg) || strings.Contains(arg, "://") && onThisMachine(arg)
	}) {
		return
	}
	for i := range args { // the folder of a server's socket: psql -h /tmp/pg
		if host, _, ok := valueOption(args[i:], "-h", "--host"); ok && strings.HasPrefix(host, "/") && !d.remotely() {
			return
		}
	}
	files := d.readFrom(input)
	for rest := args; len(rest) > 0; {
		file, after, ok := valueOption(rest, "-f", "--file")
		if !ok {
			file, after = rest[0], rest[1:]
			if over && strings.ContainsRune(file, elsewhere) {
				file = "" // the address, mostly
			}
		}
		files, rest = append(files, file), after
	}
	if slices.ContainsFunc(files, func(arg string) bool {
		return over && strings.ContainsRune(arg, elsewhere) || migrationFile.MatchString(arg) || strings.HasSuffix(arg, ".sql") && migrationFile.MatchString(path.Join(run.cwd, arg))
	}) {
		d.refuse(answer{Rule: ruleDatabase}, unchanged,
			"This runs a migration file on whichever database the address names, and leaves nothing in its migration history.",
			"For the local database, write its address out (postgresql://postgres:postgres@127.0.0.1:54322/postgres). For a hosted one, use "+runbook+".")
	}
}

// Fields of a repository that say who can see it.
var visibility = regexp.MustCompile(`(?i)^(?:visibility|private)=`)

// repositoryLoss refuses `gh repo delete` for a repository that the command does not also
// name in HOV_GUARD_REMOVE.
func (d *decider) repositoryLoss(run running, args []string) {
	const does = "`gh repo delete` deletes a repository on GitHub with its issues, pull requests and releases."
	var names []string
	spared := false
	for _, arg := range args {
		switch {
		case arg == keep.KeepsForks:
			spared = true
		case arg == "--yes" || arg == "--confirm":
		case strings.HasPrefix(arg, "-"): // the shell can still make another option of it: --{yes,accept...}
			d.refuse(answer{Rule: ruleRepo, Fixed: true}, refused, does,
				"The options let through with it are --yes, --confirm and "+keep.KeepsForks+". Set to true, that last one also deletes every fork, other people's too, and no copy of this one holds those.", askFirst)
			return
		default:
			names = append(names, repositoryName(arg))
		}
	}
	if spared && len(names) == 1 && names[0] != "" && d.onlyAsked(run, names) {
		return
	}
	name := "<owner>/<name>"
	if len(names) == 1 && names[0] != "" {
		name = names[0]
	}
	way := keep.AfterClone(name)
	if !run.hereOnGitHub() {
		way = keep.Meant("delete one repository to a command, with its name written out, %s=%s in front of the whole command and %s at the end.", keep.Named, name, keep.KeepsForks)
	}
	d.refuse(answer{Rule: ruleRepo}, refused, does, way)
}

// repositoryByAddress refuses deleting a repository through GitHub's API, whatever the
// command names. The API also deletes the forks of a private one, so what this offers is gh.
func (d *decider) repositoryByAddress(run running, host, address string) {
	const does = "A DELETE on repos/<owner>/<name> deletes that repository on GitHub with its issues, pull requests and releases."
	if _, rest, ok := strings.Cut(address, "://"); ok {
		host, address, _ = strings.Cut(rest, "/")
	}
	if host != "" && host != "github.com" && host != "api.github.com" || !run.hereOnGitHub() {
		d.refuse(answer{Rule: ruleRepo, Fixed: true}, refused, does, askFirst)
		return
	}
	address, _, _ = strings.Cut(address, "?")
	_, name, _ := strings.Cut("/"+address, "/repos/")
	if name = repositoryName(name); name == "" {
		name = "<owner>/<name>"
	}
	d.refuse(answer{Rule: ruleRepo, Fixed: true}, refused, does, "It takes the forks of a private repository too, so it is not let through.", keep.AfterClone(name))
}

// repositoryName is a repository on GitHub as gh takes it and a line to paste can hold it,
// or "" when the command does not write it out. Without its owner it is another one for
// another login.
func repositoryName(arg string) string {
	if m := aRepository.FindStringSubmatch(arg); m != nil {
		return strings.TrimSuffix(m[1], ".git")
	}
	return ""
}

var aRepository = regexp.MustCompile(`^(?:https://github\.com/)?((?:\w[\w.-]*/){1,2}[\w.-]*\w[\w.-]*)/?$`)

// hereOnGitHub reports a command that a line of its own, typed in the same place, would
// find the same server with.
func (run running) hereOnGitHub() bool {
	run.piped = false // more names, for the same gh
	return run.plain() && !ghSet.MatchString(run.set)
}

var ghSet = regexp.MustCompile(`\bGH_(?:HOST|CONFIG_DIR)\b`)

// githubLoss refuses deleting an issue, a gist or a release that the command does not
// also name in HOV_GUARD_REMOVE.
func (d *decider) githubLoss(run running, kind string, args []string) {
	var names []string
	for len(args) > 0 {
		if _, rest, ok := valueOption(args, "-R", "--repo"); ok {
			args = rest
			continue
		}
		if args[0] == "--help" || args[0] == "-h" {
			return
		}
		if !strings.HasPrefix(args[0], "-") {
			names = append(names, args[0])
		}
		args = args[1:]
	}
	if d.onlyAsked(run, names) {
		return
	}
	d.refuse(answer{Rule: ruleRepo}, refused,
		fmt.Sprintf("This deletes a %s on GitHub with everything attached to it, and nothing brings it back.", kind),
		keep.Meant("set %s=<name> on the same command, the name as the command writes it.", keep.Named))
}

func (d *decider) seen() {
	d.refuse(answer{Rule: ruleVisibility, Fixed: true}, unchanged,
		"This changes who can see a repository. What is public once stays copied elsewhere, and a public one made private loses its stars and forks for good.", askFirst)
}

// publishes refuses handing a file of credentials to GitHub as text or as an attachment.
func (d *decider) publishes(args []string, input shellInputData) {
	kind, files := args[0], []string(nil)
	attaches := kind == "gist" && args[1] == "create" || kind == "release" && (args[1] == "create" || args[1] == "upload")
	switch kind {
	case "pr", "issue", "gist", "release", "discussion", "api":
	default:
		return
	}
	edits, creates := kind == "gist" && args[1] == "edit", kind == "gist" && args[1] == "create"
	for args = args[1:]; len(args) > 0; {
		if file, rest, ok := valueOption(args, "-a", "--add"); ok && edits {
			files, args = append(files, file), rest
			continue
		}
		if kind == "api" {
			if field, rest, ok := valueOption(args, "-F", "--field"); ok {
				if _, file, read := strings.Cut(field, "=@"); read {
					files = append(files, file)
				}
				args = rest
				continue
			}
		}
		if file, rest, ok := valueOption(args, "-F", "--body-file", "--notes-file", "--input"); ok {
			files, args = append(files, file), rest
			continue
		}
		if _, rest, ok := valueOption(args, "-t", "--title", "-n", "--notes", "-b", "--body"); ok {
			args = rest
			continue
		}
		// Elsewhere -d is a draft and -f fills in the text: no value follows.
		if kind == "gist" {
			if _, rest, ok := valueOption(args, "-d", "--desc", "-f", "--filename"); ok {
				args = rest
				continue
			}
		}
		if attaches && !strings.HasPrefix(args[0], "-") {
			file, _, _ := strings.Cut(args[0], "#") // the label of a release file
			files = append(files, file)
		}
		args = args[1:]
	}
	if slices.Contains(files, "-") || creates && len(files) == 1 {
		if from := d.readFrom(input); input.pipe == nil || len(from) > 0 && from[0] == "cat" {
			files = append(files, from...)
		}
	}
	if i := slices.IndexFunc(files, holdsSecrets); i >= 0 {
		d.refuse(answer{Rule: ruleSecret, Fixed: true}, unsent,
			fmt.Sprintf("%s is a file of credentials. On GitHub it is read and copied within minutes, and deleting it there does not take it back.", files[i]),
			askFirst)
	}
}

// holdsSecrets goes by the name alone, and is narrower than sensitiveFile: that one also
// protects files nobody would call a secret, such as anything below .git.
func holdsSecrets(name string) bool {
	base := path.Base(name)
	switch base {
	case ".env", ".netrc", ".pgpass", ".git-credentials", ".npmrc", ".pypirc", "credentials.json", ".credentials.json":
		return true
	}
	if kind, ok := strings.CutPrefix(base, ".env."); ok {
		return !slices.Contains([]string{"example", "sample", "template", "dist", "defaults"}, kind)
	}
	full := "/" + name
	return strings.HasSuffix(full, "/etc/shadow") || strings.HasSuffix(full, "/.aws/credentials") ||
		strings.Contains(full, "/.ssh/") && !strings.HasSuffix(base, ".pub") && base != "config" && base != "known_hosts"
}

// curl refuses the one request to GitHub that deletes a whole repository.
func (d *decider) curl(run running) {
	args := d.spelled(run)
	deletes := false
	for i, arg := range args {
		method, long := strings.CutPrefix(arg, "--request")
		switch {
		case long:
			method = strings.TrimPrefix(method, "=")
		case len(arg) > 1 && arg[0] == '-' && arg[1] != '-' && strings.Contains(arg, "X"):
			_, method, _ = strings.Cut(arg, "X")
		default:
			continue
		}
		if method == "" && i+1 < len(args) {
			method = args[i+1]
		}
		deletes = strings.EqualFold(method, "DELETE")
	}
	if i := slices.IndexFunc(args, func(arg string) bool {
		return strings.Contains(arg, "api.github.com/") && wholeRepository(arg)
	}); deletes && i >= 0 {
		d.repositoryByAddress(run, "", args[i])
	}
	opens := slices.ContainsFunc(args, opensLock.MatchString)
	if !opens && !slices.ContainsFunc(args, setsLock.MatchString) { // its data is in a variable, a heredoc or a pipe
		opens = opensLock.MatchString(d.typed)
	}
	for _, arg := range args {
		if does := cloudCall(arg, deletes, opens, d.typed); does != "" {
			d.refuse(answer{Rule: ruleCloud, Fixed: true}, refused, "This call to the Hetzner API "+does+".", askFirst)
		}
	}
}

// opensLock is the data that switches a delete lock off at Hetzner, setsLock any data for that address.
var (
	opensLock = regexp.MustCompile(`"(?:delete|rebuild)\\?"\s*:\s*false`)
	setsLock  = regexp.MustCompile(`"(?:delete|rebuild)"\s*:`)
)

// What a curl to this address does to a cloud server or its data, as `hcloud` would say
// it, or "". A rebuild is a POST, which curl also sends for any -d, and nothing else is
// served at its address. The first part of the address may be in a variable, in a command
// that names Hetzner.
func cloudCall(address string, deletes, opens bool, command string) string {
	_, rest, ok := strings.Cut(address, "api.hetzner.cloud/v1/")
	if !ok {
		if !strings.HasPrefix(address, string(elsewhere)) || !strings.Contains(strings.ToLower(command), "hetzner") {
			return ""
		}
		_, rest, _ = strings.Cut(address, "/")
		rest = strings.TrimPrefix(rest, "v1/")
	}
	rest, _, _ = strings.Cut(rest, "?")
	parts := strings.Split(strings.Trim(rest, "/"), "/")
	switch {
	case len(parts) == 2 && deletes:
		return destroysCloud[parts[0]+" delete"]
	case len(parts) == 4 && parts[0] == "servers" && parts[2] == "actions" && parts[3] == "rebuild":
		return destroysCloud["servers rebuild"]
	case len(parts) == 4 && destroysCloud[parts[0]+" delete"] != "" && parts[2] == "actions" && parts[3] == "change_protection" && opens:
		return unlocksServer
	}
	return ""
}
