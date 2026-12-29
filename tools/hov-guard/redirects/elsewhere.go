package main

import (
	"cmp"
	"net"
	"path"
	"regexp"
	"slices"
	"strings"
	"sync"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// Deletes whose data is not a file in this machine's folders: a hosted database, a
// database on a server, a container volume, a repository on GitHub. No checkout, copy
// of unpushed work or home backup holds any of it.
const (
	ruleDatabase = "database"
	ruleRows     = "rows" // overwriting a value in every row of a table
	ruleVolume   = "volume"
)

// spelled gives each argument as far as the command writes it out: elsewhere stands
// for the parts only a running shell knows.
func (d *decider) spelled(run running) []string {
	args := make([]string, len(run.raw))
	for i, w := range run.raw {
		text, ok := d.handed(unslashed(w.Parts), "")
		if !ok {
			text = string(elsewhere)
		}
		args[i] = text
	}
	return args
}

// onlyAsked reports that the command names every one of these databases or volumes in
// HOV_GUARD_REMOVE. Names that arrive on standard input are never among them.
func (d *decider) onlyAsked(run running, names []string) bool {
	return !run.piped && !slices.ContainsFunc(names, func(name string) bool {
		return !slices.ContainsFunc(d.purpose, func(list string) bool {
			return slices.Contains(filepath.SplitList(list), name)
		})
	})
}

// The package runners that can start a package's tool.
var runners = map[string]bool{"npx": true, "pnpx": true, "bunx": true, "pnpm": true, "npm": true, "yarn": true, "bun": true}

// startedBy gives what a package's tool is handed, started by its name or through a
// package runner. A script of the same name (`pnpm run supabase`) is not read.
func startedBy(name string, args []string, tool string) ([]string, bool) {
	if name == tool {
		return args, true
	}
	program, rest := startedIn(name, args)
	return rest, program == tool
}

// startedIn gives the program a package runner starts, "" when it starts none, and what
// that program is handed.
func startedIn(runner string, args []string) (string, []string) {
	options := []string{"-p", "--package", "--filter", "-F", "-C", "--dir", "--cwd", "--prefix", "--workspace"}
	if runner != "pnpm" { // where -w is a switch
		options = append(options, "-w")
	}
	for verbs := 0; len(args) > 0; {
		if _, rest, ok := valueOption(args, options...); ok {
			args = rest
			continue
		}
		word := args[0]
		args = args[1:]
		switch {
		case strings.HasPrefix(word, "-"):
		case verbs == 0 && (word == "exec" || word == "dlx" || word == "x"):
			verbs++
		default:
			program, _, _ := strings.Cut(path.Base(word), "@")
			return program, args
		}
	}
	return "", nil
}

// dockerHost is what Docker calls this machine from inside a container.
const dockerHost = "host.docker.internal"

// onThisMachine reports a database address whose host is this machine. A host the
// command does not write out is not.
func onThisMachine(address string) bool {
	_, host, _ := strings.Cut(address, "://")
	if end := strings.IndexAny(host, "/?#"); end >= 0 {
		host = host[:end]
	}
	host = host[strings.LastIndex(host, "@")+1:]
	if name, _, err := net.SplitHostPort(host); err == nil {
		host = name
	}
	return strings.EqualFold(host, "localhost") || host == dockerHost || net.ParseIP(strings.Trim(host, "[]")).IsLoopback()
}

// supabase reads what a Supabase command is aimed at. With none of these options a reset
// is the local database's, and a push the hosted one's.
func (d *decider) supabase(run running, input shellInputData) {
	args, ok := startedBy(run.name, d.spelled(run), "supabase")
	if !ok {
		return
	}
	var t aim
	folder, project, volumes, every := ".", "", false, false
	for len(args) > 0 {
		if value, rest, ok := valueOption(args, "--workdir"); ok {
			folder, args = value, rest
			continue
		}
		if value, rest, ok := valueOption(args, "--project-id"); ok {
			project, args = value, rest
			continue
		}
		if address, rest, ok := valueOption(args, "--db-url"); ok {
			if onThisMachine(address) && !d.remotely() {
				t.here = true
			} else {
				t.remote = true
			}
			args = rest
			continue
		}
		if _, rest, ok := valueOption(args, "--project-ref"); ok {
			t.remote, args = true, rest
			continue
		}
		if _, rest, ok := valueOption(args, "--profile", "--output", "-o", "--output-format", "--log-level", "--agent", "--dns-resolver", "--network-id",
			"--version", "--last", "--sql-paths", "--password", "-p", "--file", "-f"); ok {
			args = rest
			continue
		}
		switch arg := args[0]; {
		case arg == "--help" || arg == "-h":
			return
		case arg == "--linked" || arg == "--linked=true" || arg == "--remote" || strings.HasPrefix(arg, "--remote="):
			t.remote = true
		case arg == "--local" || arg == "--local=true":
			t.here = true
		case arg == "--dry-run" || arg == "--dry-run=true":
			t.dry = true
		case arg == "-r" || arg == "--recursive":
			t.recursive = true
		case arg == "--no-backup" || arg == "--no-backup=true":
			volumes = true
		case arg == "--all" || arg == "--all=true":
			every = true
		case !strings.HasPrefix(arg, "-"):
			t.words = append(t.words, arg)
		}
		args = args[1:]
	}
	if volumes && len(t.words) > 0 && t.words[0] == "stop" {
		d.stack(run, folder, project, every)
		return
	}
	d.hosted(run, t, input)
}

var projectID = regexp.MustCompile(`(?m)^\s*project_id\s*=\s*["']([^"']+)["']`)

// stack refuses stopping a local Supabase stack together with its data, which every checkout
// with the same project id shares. One that has only a scratch folder can go.
func (d *decider) stack(run running, folder, project string, every bool) {
	keeps := "Leave --no-backup off: `supabase stop` keeps the data, and the next start has it."
	if every {
		d.refuse(answer{Rule: ruleVolume, Fixed: true}, refused, "With --all and --no-backup, `supabase stop` deletes the local database and files of every project on this machine.", keeps)
		return
	}
	full, ok := spot(run.cwd, folder)
	ok = ok && !run.away && !strings.ContainsRune(folder, elsewhere)
	if !ok && project == "" {
		return
	}
	if ok {
		full = filepath.Clean(full)
		own := "" // the id in the project's own settings, which the command looks for upwards too
		for at := full; ; at = filepath.Dir(at) {
			if text, err := os.ReadFile(at + "/supabase/config.toml"); err == nil {
				if said := projectID.FindSubmatch(text); said != nil {
					own = string(said[1])
				}
				full = at
				break
			}
			if folder != "." || at == filepath.Dir(at) {
				break
			}
		}
		own = cmp.Or(own, filepath.Base(full))
		if (project == "" || project == own) && d.scratchOnly(full) {
			return
		}
		project = cmp.Or(project, own)
	}
	if project != "" && d.onlyAsked(run, []string{project}) {
		return
	}
	d.refuse(answer{Rule: ruleVolume}, refused, "With --no-backup, `supabase stop` also deletes the project's local database and files. Every checkout with the same project id uses that one stack, other agents' too.",
		keeps, keep.Meant("write the project's id out: %s=%s supabase stop --no-backup.", keep.Named, onlyName([]string{project})))
}

// scratchOnly reports a scratch folder that is no checkout of a project that is also elsewhere.
func (d *decider) scratchOnly(folder string) bool {
	if !d.where.Temporary(folder) {
		return false
	}
	for at := folder; d.where.Temporary(at) && at != filepath.Dir(at); at = filepath.Dir(at) {
		if _, err := os.Stat(at + "/.git"); err == nil {
			return false
		}
	}
	return true
}

// testDatabase is the name of a database that a test run makes and drops: shop_test,
// ci_4021, tmp-orders.
var testDatabase = regexp.MustCompile(`(?i)^(?:.*[_-])?(?:tests?|testing|ci|tmp|temp|scratch)(?:[_-]?\d+)?$|(?i)^(?:tests?|ci|tmp|temp|scratch)[_-]`)

// realDatabase is one whose name says test and something else too: shop_prod_test, or the
// ab_test that holds the results of A/B tests.
var realDatabase = regexp.MustCompile(`(?i)(?:^|[_-])(?:prod|production|live|backups?|bak|main|master)(?:$|[_-])|^ab[_-]?tests?$`)

func forTests(name string) bool {
	return testDatabase.MatchString(name) && !realDatabase.MatchString(name)
}

// undotted is a host without a dot, with its port or not. A host in a variable is none.
var undotted = regexp.MustCompile(`^[\w-]+(?::\d+)?$`)

// nearby reports the host of a database server that is on this machine, or a socket. Of
// several, separated by commas, a client may take any.
func nearby(hosts string) bool {
	return !slices.ContainsFunc(strings.Split(hosts, ","), func(host string) bool {
		neighbour := contained() && undotted.MatchString(host)
		return host != "" && !strings.HasPrefix(host, "/") && !strings.HasPrefix(strings.ToLower(host), "%2f") && !neighbour && !onThisMachine("://"+host)
	})
}

// contained reports that the agent works in a container. A name without a dot is another
// container of the same project there, and another machine anywhere else.
var contained = sync.OnceValue(func() bool {
	return slices.ContainsFunc([]string{"/.dockerenv", "/run/.containerenv"}, func(mark string) bool {
		_, err := os.Lstat(mark)
		return err == nil
	})
})

// besideServer are the settings in one that say nothing about which server it is.
var besideServer = regexp.MustCompile(`(?i)(?:^|\s)(?:password|user|dbname|port)\s*=\s*\S*`)

// itsPort is the port behind the name of a server, which may be in a variable.
var itsPort = regexp.MustCompile(`:[\d` + string(elsewhere) + `]*$`)

// addressPart is a setting in the address of a PostgreSQL database, `host=db dbname=shop` or
// `postgresql:///shop?host=db`, that says which server it is on.
var addressPart = regexp.MustCompile(`(?i)(?:^|[\s?&])(host|hostaddr|service)\s*=\s*'?([^\s'&]*)`)

// server reads the address of a database: whether it names a server, and whether that is on
// another machine or in a variable. A name alone is no address.
func server(address string) (named, far bool) {
	told := besideServer.ReplaceAllString(address, " ")
	if before, rest, ok := strings.Cut(told, "://"); ok {
		rest, asked, _ := strings.Cut(rest, "?")
		rest, _, _ = strings.Cut(rest, "/")
		told = before + itsPort.ReplaceAllString(rest[strings.LastIndex(rest, "@")+1:], "") + asked
	}
	if address == dynamic || strings.ContainsRune(told, elsewhere) {
		return true, true
	}
	if _, rest, ok := strings.Cut(address, "://"); ok {
		if end := strings.IndexAny(rest, "/?#"); end >= 0 {
			rest = rest[:end]
		}
		if rest = itsPort.ReplaceAllString(rest[strings.LastIndex(rest, "@")+1:], ""); rest != "" {
			named, far = true, !nearby(rest)
		}
	}
	for _, part := range addressPart.FindAllStringSubmatch(address, -1) {
		named, far = true, far || strings.EqualFold(part[1], "service") || !nearby(part[2])
	}
	return named, far
}

// Variables that name the server of a database client that is not told one.
var (
	serverNames    = []string{"PGHOST", "PGHOSTADDR", "PGSERVICE", "MYSQL_HOST"}
	serverSettings = regexp.MustCompile(`\b(` + strings.Join(serverNames, "|") + `)=["']?([^\s"';&|)]*)`)
)

const pgRestoreValued = "-d --dbname -h --host -p --port -U --username -f --file -F --format -j --jobs -L --use-list -n --schema -N --exclude-schema -P --function -S --superuser -t --table -T --trigger -I --index --section --role --filter --restrict-key"

// inName finds the variable that pg_restore is given for -d. justName tells one that holds the
// name of a database, such as POSTGRES_DB, and anAddress one that holds where it is, such as
// DATABASE_URL. SUPABASE_DB may be either, and db in small letters is a loop's own.
var (
	inName    = regexp.MustCompile(`\s(?:-\w*d|--dbname)[\s=]*["']?\$\{?(\w+)`)
	justName  = regexp.MustCompile(`(?i)db_?name$|database_?name$|^(?:POSTGRES_DB|POSTGRESQL_DATABASE|DB_DATABASE|PGDATABASE)$|local|^(?-i:[a-z]*db)$`)
	anAddress = regexp.MustCompile(`(?i)^\d|ur[il]|dsn|conn|addr|prod`)
)

// pgRestore refuses pg_restore --clean on a hosted database. With no -d it only prints SQL.
func (d *decider) pgRestore(run running) {
	var args []string
	for _, arg := range d.spelled(run) { // -cvd shop
		for len(arg) > 2 && arg[0] == '-' && strings.IndexByte("acCelORsvwWx1", arg[1]) >= 0 {
			args, arg = append(args, arg[:2]), "-"+arg[2:]
		}
		args = append(args, arg)
	}
	l := readLine(args, strings.Fields(pgRestoreValued))
	address := l.value("-d", "--dbname")
	if address == "" || !l.has("-c --clean") || l.has("-l --list --help --version") {
		return
	}
	named, far := server(address)
	host := l.value("-h", "--host")
	if found := inName.FindAllStringSubmatch(run.set, -1); far && len(found) > 0 && !strings.ContainsAny(address, "=:") {
		far = slices.ContainsFunc(found, func(m []string) bool {
			return anAddress.MatchString(m[1]) || host == "" && !justName.MatchString(m[1])
		})
		named = far
	}
	if host != "" {
		named, far = true, far || !nearby(host)
	}
	if !far && !d.goesAway(run, named) {
		return
	}
	lines := []string{refused, "`pg_restore --clean` drops each table of a hosted database before it puts the older one in its place."}
	if !d.remotely() && strings.ContainsRune(address, elsewhere) {
		lines = append(lines, "If the database is on this machine, add `-h localhost`, or write its address out instead of the variable.")
	}
	d.refuse(answer{Rule: ruleDatabase, Fixed: true}, append(lines, askFirst)...)
}

// goesAway reports that a database client goes to a server on another machine because it runs
// there or by what is set around it, or that nobody can say. named: it is told a server.
func (d *decider) goesAway(run running, named bool) bool {
	if d.remotely() {
		return true
	}
	set := map[string]string{}
	for _, name := range serverNames {
		set[name] = os.Getenv(name)
	}
	for _, one := range serverSettings.FindAllStringSubmatch(run.set, -1) { // the last one counts
		set[one[1]] = one[2]
	}
	return !nearby(set["PGHOSTADDR"]) || !named && (set["PGSERVICE"] != "" || !nearby(set["PGHOST"]) || !nearby(set["MYSQL_HOST"]))
}

// shortens reports a long option that is the beginning of one of these: --hos=db.
func shortens(arg string, options ...string) bool {
	name, _, _ := strings.Cut(arg, "=")
	return len(name) > 3 && slices.ContainsFunc(options, func(option string) bool { return strings.HasPrefix(option, name) })
}

func (d *decider) dropdb(run running) {
	var names, login []string
	named, far := false, false
	alike := run.plain() // pg_dump can be told to go where this one goes
	for args := d.spelled(run); len(args) > 0; {
		if rest := strings.TrimLeft(args[0], "-eifwW"); !strings.HasPrefix(args[0], "--") && len(rest) > 0 && len(rest) < len(args[0])-1 {
			args = append([]string{"-" + rest}, args[1:]...) // -ehdb.example.com
		}
		if host, rest, ok := valueOption(args, "-h", "--host"); ok {
			named, far, args = true, far || !nearby(host), rest
			login = append(login, "-h", host)
			continue
		}
		if address, rest, ok := valueOption(args, "--maintenance-db"); ok {
			is, away := server(address)
			named, far, args = named || is, far || away, rest
			alike = false
			continue
		}
		if port, rest, ok := valueOption(args, "-p", "--port"); ok {
			args, login = rest, append(login, "-p", port)
			continue
		}
		if user, rest, ok := valueOption(args, "-U", "--username"); ok {
			args, login = rest, append(login, "-U", user)
			continue
		}
		if strings.Contains(args[0], "=") {
			far, alike = far || shortens(args[0], "--host", "--maintenance-db"), false
		}
		switch arg := args[0]; {
		case arg == "--help" || arg == "-?" || arg == "--version" || arg == "-V":
			return
		case !strings.HasPrefix(arg, "-"):
			names = append(names, arg)
		}
		args = args[1:]
	}
	throwaway := !far && !d.goesAway(run, named) && !run.piped && len(names) > 0 && !slices.ContainsFunc(names, func(name string) bool { return !forTests(name) })
	if throwaway || d.onlyAsked(run, names) {
		return
	}
	d.refuse(answer{Rule: ruleDatabase}, refused, "`dropdb` deletes a whole database, and nothing on this machine keeps a copy of it.",
		d.dumped(run, names, login, alike))
}

// serverSet is a variable that sends a client elsewhere: the line a refusal prints does not
// have it, and would copy one server and delete on the other.
var serverSet = regexp.MustCompile(`\b(?:PG[A-Z]+|DOCKER_HOST|DOCKER_CONTEXT|DOCKER_CONFIG|CONTAINER_HOST|CONTAINER_CONNECTION)=`)

// plain reports a command that a line of its own, typed by the same person in the same
// place, would find the same server with.
func (run running) plain() bool {
	return !run.away && !run.boxed && !run.other && !run.piped && !serverSet.MatchString(run.set) && !settingsRead.MatchString(run.set)
}

// settingsRead is a file of settings read into the shell before the command: . ./prod.env
var settingsRead = regexp.MustCompile(`(?:^|[;&|\s])(?:\.|source)\s+\S`)

// dumped words the way past a refused dropdb.
func (d *decider) dumped(run running, names, login []string, alike bool) string {
	name := onlyName(names)
	if !alike || slices.ContainsFunc(login, func(part string) bool { return part == "" || strings.ContainsAny(part, dynamic+string(elsewhere)) }) {
		return keep.Meant("write its name in front of the whole command: %s=%s.", keep.Named, name)
	}
	for i, part := range login {
		if !unquoted.MatchString(part) {
			login[i] = quoted(part)
		}
	}
	to := strings.Join(append(login, name), " ")
	return keep.AfterCopy(name, "dump", "pg_dump -Fc "+to, "dropdb "+to)
}

var (
	unquoted = regexp.MustCompile(`^[\w./:-]+$`)
	nameable = regexp.MustCompile(`^\w[\w.-]*$`)
)

// onlyName is the one name a command gives, as a line to paste can hold it.
func onlyName(names []string) string {
	if len(names) == 1 && nameable.MatchString(names[0]) {
		return names[0]
	}
	return "<name>"
}

// composeVolumes reports that docker compose is told to delete volumes. An option it
// does not know changes nothing about the ones it does.
func composeVolumes(args []string) bool {
	for len(args) > 0 && strings.HasPrefix(args[0], "-") {
		if _, rest, ok := valueOption(args, "-p", "--project-name", "-f", "--file", "--profile", "--ansi", "--progress", "--parallel", "--project-directory", "--env-file",
			"-H", "--host", "-c", "--context", "--log-level", "--tlscacert", "--tlscert", "--tlskey"); ok {
			args = rest
			continue
		}
		if try, _ := boolean(args[0], "--dry-run"); try {
			return false
		}
		args = args[1:]
	}
	if len(args) == 0 || args[0] != "down" && args[0] != "rm" {
		return false
	}
	down, gone := args[0] == "down", false
	for args = args[1:]; len(args) > 0 && args[0] != "--"; {
		if _, rest, ok := valueOption(args, "-t", "--timeout", "--rmi"); ok && down {
			args = rest
			continue
		}
		arg := args[0]
		args = args[1:]
		if nothing, _ := boolean(arg, "--dry-run", "--help", "-h"); nothing {
			return false
		}
		if on, ok := boolean(arg, "--volumes", "-v"); ok {
			gone = on
		} else if strings.HasPrefix(arg, "-") && !strings.HasPrefix(arg, "--") && strings.Contains(arg, "v") {
			gone = true // one word of several short options, as in -sfv or -vt 5
		}
	}
	return gone
}

// volumes refuses deleting container volumes, by name or along with the containers
// that use them.
func (d *decider) volumes(run running) {
	args := d.spelled(run)
	tool, compose := run.name, dockerLike[run.name] == "docker-compose"
	// A line to paste is only right for the server that a plain call goes to.
	asked := run
	if strings.HasPrefix(tool, "docker") { // one server for every user, where podman has one for each
		asked.other = false
	}
	alike := asked.plain()
	var names []string
	if compose {
		tool = strings.TrimSuffix(tool, "-compose")
		alike = alike && !slices.ContainsFunc(args, func(arg string) bool {
			return strings.HasPrefix(arg, "-H") || strings.HasPrefix(arg, "--host") || strings.HasPrefix(arg, "-c") || strings.HasPrefix(arg, "--context")
		})
	} else {
		all := len(args)
		args = dockerCommand(args)
		alike = alike && len(args) == all
		if len(args) < 2 {
			return
		}
		if args[0] == "compose" {
			compose, args = true, args[1:]
		}
	}
	refuse := func(lines ...string) {
		lines = append([]string{refused}, lines...)
		name := onlyName(names)
		way := keep.Meant("write its name out: %s=%s %s volume rm %s.", keep.Named, name, tool, name)
		if alike {
			// Without the first step, run makes a volume that is not there and copies nothing.
			way = keep.AfterCopy(name, "tgz", tool+" volume inspect "+name+" >/dev/null && "+tool+" run --rm -v "+name+":/from:ro docker.io/library/alpine tar cz -C /from .", tool+" volume rm "+name)
		}
		d.refuse(answer{Rule: ruleVolume}, append(lines, "What a volume holds, such as a database, has no other copy on this machine.", way)...)
	}
	switch {
	case compose:
		if composeVolumes(args) {
			refuse("With -v (--volumes), " + tool + " compose also deletes the project's volumes. Leave the option off to keep them.")
		}
	case dockerHelp(args[2:]):
	case args[0] == "volume" && args[1] == "prune":
		refuse("`" + tool + " volume prune` deletes every volume that no container uses now, whoever made it.")
	case args[0] == "system" && args[1] == "prune":
		if slices.ContainsFunc(args, func(arg string) bool { on, _ := boolean(arg, "--volumes"); return on }) {
			refuse("With --volumes, `" + tool + " system prune` also deletes volumes that no container uses now, whoever made them. Leave the option off to keep them.")
		}
	case tool == "podman" && args[0] == "system" && args[1] == "reset":
		refuse("`podman system reset` deletes every container, image and volume there is.")
	case tool == "podman" && args[0] == "volume" && args[1] == "rm" && readLine(args[2:], nil).has("--all -a"):
		refuse("`podman volume rm --all` deletes every volume there is.")
	case args[0] == "volume" && (args[1] == "rm" || args[1] == "remove"):
		names = slices.DeleteFunc(slices.Clone(args[2:]), func(arg string) bool { return strings.HasPrefix(arg, "-") })
		if !d.onlyAsked(run, names) {
			refuse()
		}
	}
}

// github refuses deleting a repository, a release, an issue or a gist, changing who can
// see a repository, and handing over a file of credentials.
func (d *decider) github(run running, input shellInputData) {
	args := d.spelled(run)
	// The repository may be named before the group, and between it and its verb.
	for at := range 2 {
		for at < len(args) {
			_, rest, ok := valueOption(args[at:], "-R", "--repo")
			if !ok {
				break
			}
			args = append(args[:at:at], rest...)
		}
	}
	if len(args) < 2 {
		return
	}
	d.publishes(args, input)
	switch args[0] {
	case "issue", "gist", "release":
		if args[1] == "delete" {
			d.githubLoss(run, args[0], args[2:])
		}
		if args[1] == "delete-asset" && len(args) > 3 {
			d.githubLoss(run, "release file", args[3:])
		}
	case "codespace", "cs":
		if l := readLine(args[2:], []string{"-c", "--codespace", "-R", "--repo", "--days", "-o", "--org", "-u", "--user"}); args[1] == "delete" && l.has("-f --force") && !l.has("-h --help") {
			d.byName(run, "gh codespace delete --force", "deletes a codespace with the changes in it that were never pushed", "it", slices.DeleteFunc([]string{l.value("-c", "--codespace")}, func(name string) bool { return name == "" }))
		}
	case "secret":
		if args[1] == "delete" || args[1] == "remove" {
			d.service(run, "gh", readLine(args, []string{"-e", "--env", "-o", "--org", "-a", "--app", "-R", "--repo"}), nil)
		}
	case "repo":
		if args[1] == "edit" && slices.ContainsFunc(args, func(arg string) bool { return arg == "--visibility" || strings.HasPrefix(arg, "--visibility=") }) {
			d.seen()
		}
		if args[1] == "delete" && !hasWord(run.args, "--help", "-h") {
			d.repositoryLoss(run, args[2:])
		}
	case "api":
		if slices.Contains(args, "graphql") {
			d.asksToEnd(run, false, []string{"https://github.example/"}, append(slices.Clone(args), input.text()))
		}
		method, address, host, shows := "", "", "", false
		for args = args[1:]; len(args) > 0; {
			if verb, rest, ok := valueOption(args, "-X", "--method"); ok {
				method, args = strings.ToUpper(verb), rest
				continue
			}
			if field, rest, ok := valueOption(args, "-f", "--raw-field", "-F", "--field"); ok {
				shows, args = shows || visibility.MatchString(field), rest
				continue
			}
			if name, rest, ok := valueOption(args, "--hostname"); ok {
				host, args = name, rest
				continue
			}
			if _, rest, ok := valueOption(args, "-H", "--header", "-q", "--jq", "-t", "--template", "-p", "--preview", "--cache", "--input"); ok {
				args = rest
				continue
			}
			if address == "" && !strings.HasPrefix(args[0], "-") {
				address = args[0]
			}
			args = args[1:]
		}
		if method == "PATCH" && shows && wholeRepository(address) {
			d.seen()
		}
		if method == "DELETE" && wholeRepository(address) {
			d.repositoryByAddress(run, host, address)
		} else if m := oneOfARelease.FindStringSubmatch(address); method == "DELETE" && m != nil {
			d.githubLoss(run, map[string]string{"gists/": "gist", "releases/": "release", "releases/assets/": "release file"}[m[1]], []string{m[2]})
		} else if method == "DELETE" {
			d.asksToEnd(run, true, []string{"https://github.example/" + strings.TrimPrefix(address, "/")}, nil)
		}
	}
}

// The API address of a release, a file of one, or a gist. A comment on a gist is not one.
var oneOfARelease = regexp.MustCompile(`(?:^|/)(gists/|releases/|releases/assets/)([^/?]+)$`)

// What the API can delete right under a repository's address without deleting it.
var repositorySettings = map[string]bool{
	"automated-security-fixes": true, "immutable-releases": true, "interaction-limits": true, "lfs": true,
	"pages": true, "private-vulnerability-reporting": true, "subscription": true, "vulnerability-alerts": true,
}

// wholeRepository reports the API address of a repository, not of something in it.
// `repos/$R` counts: a variable there holds the owner and the name, so `repos/$R/pages`
// is that repository's site.
func wholeRepository(address string) bool {
	if _, rest, ok := strings.Cut(address, "://"); ok {
		_, address, _ = strings.Cut(rest, "/")
	}
	address, _, _ = strings.Cut(address, "?")
	address = strings.TrimPrefix(strings.Trim(address, "/"), "api/v3/")
	rest, ok := strings.CutPrefix(address, "repos/")
	if !ok {
		return false
	}
	owner, name, both := strings.Cut(rest, "/")
	if !both {
		return strings.ContainsRune(owner, elsewhere)
	}
	return !strings.Contains(name, "/") && !(owner == string(elsewhere) && repositorySettings[name])
}
