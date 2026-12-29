package main

import (
	"path"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
)

// A client with an explicit command/file may never read stdin. Resolve
// input only on demand; never open a file, run a filter or expand a word.
type shellInputData struct {
	redirs []*syntax.Redirect
	pipe   *syntax.Stmt
}

var (
	echoOption   = regexp.MustCompile(`^-[neE]+$`)
	printfBreaks = strings.NewReplacer(`\n`, "\n", `\t`, "\t")
)

func (in shellInputData) text() string {
	var doc *syntax.Redirect
	for _, r := range in.redirs {
		if r.N != nil && r.N.Value != "0" {
			continue
		}
		switch r.Op {
		case syntax.Hdoc, syntax.DashHdoc, syntax.WordHdoc, syntax.RdrIn, syntax.DplIn, syntax.RdrInOut:
			doc = r // The last redirect on descriptor zero wins over a pipe.
		default:
			if r.N != nil {
				doc = nil
				in.pipe = nil
			}
		}
	}
	if doc != nil {
		if doc.Op == syntax.WordHdoc {
			text, _ := literal(doc.Word.Parts, false)
			return text
		}
		if doc.Hdoc != nil {
			return doc.Hdoc.Lit()
		}
		return ""
	}
	if in.pipe == nil || len(in.pipe.Redirs) != 0 {
		return ""
	}
	call, ok := in.pipe.Cmd.(*syntax.CallExpr)
	if !ok || len(call.Args) < 2 {
		return ""
	}
	words := make([]string, len(call.Args))
	for i, arg := range call.Args {
		s, fixed := literal(arg.Parts, false)
		if !fixed {
			return ""
		}
		words[i] = s
	}
	switch words[0] {
	case "echo":
		words = words[1:]
		escapes := false
		for len(words) > 0 && echoOption.MatchString(words[0]) {
			escapes = strings.Contains(words[0], "e")
			words = words[1:]
		}
		text := strings.Join(words, " ")
		if escapes {
			text = strings.ReplaceAll(text, `\n`, "\n")
		}
		return text
	case "printf":
		switch words[1] {
		case "%s":
			return strings.Join(words[2:], "")
		case `%s\n`, "%s\n":
			return strings.Join(words[2:], "\n")
		}
		if text := printfBreaks.Replace(words[1]); len(words) == 2 && !strings.ContainsAny(text, `%\`) {
			return text
		}
	}
	return ""
}

func isSQLClient(name string) bool {
	return slices.Contains([]string{"psql", "mysql", "mariadb", "sqlite3"}, name)
}

// harmlessStart gives the option in front of a value nobody can read, -p"$PASSWORD", when that
// says nothing about which server or database it is.
func harmlessStart(words []*syntax.Word, i int) string {
	if i >= len(words) {
		return ""
	}
	var start strings.Builder
	lead(words[i].Parts, &start)
	for _, option := range []string{"-p", "-u", "-U", "-P", "--password=", "--user=", "--username=", "--port="} {
		if start.String() == option {
			return option
		}
	}
	return ""
}

var (
	// A dump that drops each table before it makes it again.
	cleanDump = regexp.MustCompile(`\bpg_dump(?:all)?\b[^|;&]*\s(?:--clean\b|-[A-Za-z]*c)`)
	// SQL that a query writes out for a client to run: SELECT format('DROP TABLE %I', ...).
	writesSQL = regexp.MustCompile(`(?i)\bselect\b[^;]*['"]\s*(?:drop\s+(?:table|schema|database)|truncate|delete\s+from)\b`)
)

const removesData = "The database client was given a DROP, TRUNCATE or unfiltered DELETE. Check the target and its backup before removing data."

// Ask only the SQL consumer about this invocation. In particular, neither
// an unknown input nor an unrelated Docker loss is grounds for refusal.
// It gives how many of the last words are a command that runs inside a container.
func (d *decider) database(run running, input shellInputData, sh *shell) (inside int) {
	if run.piped { // xargs consumes the input itself and builds a new argv.
		return 0
	}
	args := make([]string, len(run.args))
	for i, arg := range run.args {
		args[i] = dynamic
		if arg.known && !arg.all {
			args[i] = arg.text
		} else if start := harmlessStart(run.raw, i); start != "" {
			args[i] = start + "x"
		}
	}
	a := assessment{strictSQL: true, scratch: func(file string) bool {
		full, ok := spot(run.cwd, file)
		return ok && !run.away && !ofTheRun(run.cwd, file) && d.where.Temporary(filepath.Clean(full))
	}, sent: func(named bool) bool { return d.goesAway(run, named) }}
	if tool := dockerLike[run.name]; tool != "" {
		defer func(was bool) { d.apart = was }(d.apart)
		d.apart = d.apart || d.container(run, 0, true, sh).far
		a.docker(tool, args, input)
	} else {
		a.sql(run.name, args, input)
	}
	d.lost(a)
	if a.far {
		d.handedSQL(run, a, input, sh)
	}
	if len(a.inside) > 0 {
		d.served(run, a.inside, a.fed, d.remotely())
	}
	return len(a.inside)
}

// handedSQL judges what a client on another machine's database is given in a file, and what the
// command in front of the pipe writes for it. A migration is meant to change tables.
func (d *decider) handedSQL(run running, a assessment, input shellInputData, sh *shell) {
	files := a.reads
	if a.streams {
		if input.pipe != nil {
			from := sh.written(input.pipe)
			if cleanDump.MatchString(from) || isSQLClient(strings.TrimSpace(first(from))) && writesSQL.MatchString(from) {
				d.statement(sqlRemoval)
				return
			}
		}
		for _, r := range input.redirs {
			if r.Op == syntax.RdrIn && (r.N == nil || r.N.Value == "0") {
				text, _ := d.handed(unslashed(r.Word.Parts), "")
				files = append(files, text)
			}
		}
		if input.pipe != nil {
			if from, ok := input.pipe.Cmd.(*syntax.CallExpr); ok && len(from.Args) > 1 && from.Args[0].Lit() == "cat" {
				for _, w := range from.Args[1:] {
					text, _ := d.handed(unslashed(w.Parts), "")
					files = append(files, text)
				}
			}
		}
	}
	for _, file := range files {
		at := file
		if !filepath.IsAbs(at) {
			if run.cwd == "" {
				continue
			}
			at = filepath.Join(run.cwd, file)
		}
		if strings.Contains(strings.ToLower(at), "migrat") {
			continue
		}
		if text, ok := d.fileText(at); ok {
			d.statement(sqlLoss(text, run.name, true))
		}
	}
}

// first is the first word of a text.
func first(text string) string {
	if words := strings.Fields(text); len(words) > 0 {
		return words[0]
	}
	return ""
}

// boxed reads those words as the command they are: docker exec web dropdb shop, or kubectl
// exec db-0 -- sh -c "dropdb shop". Its files are not judged, and the names of its neighbours
// have no dot.
func (d *decider) boxed(st *syntax.Stmt, c *syntax.CallExpr, run running, words int, within *container, sh *shell) {
	if words == 0 || words > len(run.args) || len(run.raw) != len(run.args) {
		return
	}
	if sh.depth >= maxDepth {
		d.lose(sh.written(st), sh.skipReason())
		return
	}
	at := len(run.args) - words
	name := path.Base(run.args[at].text)
	defer func(was func() bool, box, apart bool, in *container, purpose []string) {
		contained, d.box, d.apart, d.within, d.purpose = was, box, apart, in, purpose
	}(contained, d.box, d.apart, d.within, d.purpose)
	d.apart = d.remotely() // docker --context prod exec a docker exec b ...
	contained, d.box, d.within = func() bool { return true }, true, within
	in := *sh
	in.depth++
	in.env = ""
	if shells[name] {
		in.env = " " + run.set // docker exec -e RAILS_ENV=production web sh -c '...'
	}
	in.lost()
	if within != nil {
		in.cwd, in.named = within.cwd, within.cwd
	}
	d.program(st, c, run.args[at:], run.raw[at:], running{cwd: in.cwd, away: run.away, boxed: true, inside: true}, &in)
}

// lost refuses what the reading of a database client found.
func (d *decider) lost(a assessment) {
	if slices.Contains(a.Loss, "sql") {
		d.statement(sqlRemoval)
	} else if slices.Contains(a.Loss, ruleRows) {
		d.statement(sqlEveryRow)
	}
}

// statement refuses SQL for what it does to the data that is there.
func (d *decider) statement(does loss) {
	switch does {
	case sqlRemoval:
		d.refuse(answer{Rule: "sql", Fixed: true}, unwritten, removesData, askFirst)
	case sqlEveryRow:
		d.refuse(answer{Rule: ruleRows}, unwritten,
			"The database client was given an UPDATE with no WHERE, which overwrites that column in every row, and nothing keeps the old values.",
			"If every row is meant, say so in the statement: UPDATE ... WHERE true.")
	}
}

// Long options of the clients that take no value. One that is not listed ends the
// reading, since the word after it may be its value and not a statement.
var sqlSwitches = map[string][]string{
	"psql": {"--csv", "--echo-all", "--echo-errors", "--echo-hidden", "--echo-queries", "--expanded", "--html",
		"--no-align", "--no-password", "--no-psqlrc", "--no-readline", "--password", "--quiet", "--single-line",
		"--single-transaction", "--tuples-only"},
	"mysql": {"--batch", "--column-names", "--compress", "--force", "--html", "--no-auto-rehash", "--quick", "--raw",
		"--silent", "--skip-auto-rehash", "--skip-column-names", "--skip-ssl", "--ssl", "--table", "--unbuffered",
		"--verbose", "--vertical", "--xml"},
}

// Only inspect SQL-bearing positions. A database name, a variable, and
// the path of a command file are not SQL. Even a SELECT can call functions:
// failure to recognize a loss never makes a client invocation routine.
func (a *assessment) sql(tool string, args []string, input shellInputData) {
	var queries []string
	stdin := true
	position := 0
	memory := false
	// Which server: told on the command line, on another machine, in a file of options.
	named, far, filed := false, false, false
	address := func(text string) {
		is, away := server(text)
		named, far = named || is, far || away
	}
	for len(args) > 0 {
		arg := args[0]
		if arg == "--" && tool != "sqlite3" {
			// Further operands are not query options. Keep previous actions.
			break
		}
		if arg == dynamic && a.strictSQL && tool != "sqlite3" {
			// The address of the database, mostly. Options in a variable are not read.
			far, args = true, args[1:]
			continue
		}
		if arg == dynamic {
			a.review("sql")
			stdin = false // Unknown options may redirect input.
			break
		}
		if !strings.HasPrefix(arg, "-") {
			if tool == "sqlite3" {
				if position == 0 {
					memory = arg == ":memory:" || arg == "" || a.scratch != nil && a.scratch(arg)
				} else {
					queries = append(queries, arg)
					stdin = false
				}
			}
			position++
			address(arg)
			args = args[1:]
			continue
		}
		switch tool {
		case "psql":
			if a.strictSQL && slices.Contains(sqlSwitches["psql"], arg) {
				args = args[1:]
				continue
			}
			// Short options can be clustered, e.g. -Atc. Stop at the first
			// value-taking flag, even if the value begins with another flag.
			if rest := strings.TrimLeft(arg[1:], "1abAeEnqstwxXW"); len(rest) < len(arg)-1 {
				if rest == "" {
					args = args[1:]
					continue
				}
				if rest[0] == '-' {
					a.review("sql")
					return
				}
				args[0] = "-" + rest
			}
			if query, rest, ok := valueOption(args, "-c", "--command"); ok {
				queries, args, stdin = append(queries, query), rest, false
				continue
			}
			if file, rest, ok := valueOption(args, "-f", "--file"); ok {
				if file == "-" {
					queries = append(queries, input.text())
					input = shellInputData{} // The stream is consumed only once.
				} else {
					a.review("sql")
					a.reads = append(a.reads, file)
				}
				args, stdin = rest, false
				continue
			}
			if host, _, ok := valueOption(args, "-h", "--host"); ok {
				named, far = true, far || !nearby(host)
			}
			if text, _, ok := valueOption(args, "-d", "--dbname"); ok {
				address(text)
			}
			if _, rest, ok := valueOption(args, "-d", "-h", "-p", "-U", "-v", "-P", "-o", "-L", "-F", "--dbname", "--host", "--port", "--username", "--set", "--variable", "--pset", "--output"); ok {
				args = rest
				continue
			}
		case "mysql", "mariadb":
			if a.strictSQL {
				// Clustered short options, e.g. -Ne, as above.
				rest := strings.TrimLeft(arg[1:], "ABCEGHLNWXfinqrstvw")
				if rest == "" || slices.Contains(sqlSwitches["mysql"], arg) {
					args = args[1:]
					continue
				}
				if len(rest) < len(arg)-1 {
					args[0] = "-" + rest
				}
			}
			if query, rest, ok := valueOption(args, "-e", "--execute"); ok {
				queries, args, stdin = append(queries, query), rest, false
				continue
			}
			if host, _, ok := valueOption(args, "-h", "--host"); ok {
				named, far = true, far || !nearby(host)
			}
			filed = filed || strings.HasPrefix(arg, "--defaults-") || shortens(arg, "--login-path")
			if _, rest, ok := valueOption(args, "-D", "-h", "-P", "-u", "-S", "--database", "--host", "--port", "--user", "--socket", "--defaults-file"); ok {
				args = rest
				continue
			}
			if arg == "-B" || arg == "-N" || arg == "--batch" || strings.HasPrefix(arg, "-p") || strings.HasPrefix(arg, "--password=") {
				args = args[1:]
				continue
			}
		case "sqlite3":
			if query, rest, ok := valueOption(args, "-cmd", "--cmd"); ok {
				queries, args = append(queries, query), rest
				continue
			}
			if arg == "-batch" || arg == "-bail" {
				args = args[1:]
				continue
			}
		}
		if a.strictSQL && strings.HasPrefix(arg, "--") && strings.Contains(arg, "=") {
			far = far || shortens(arg, "--host", "--dbname")
			args = args[1:] // any other option with its value attached
			continue
		}
		a.review("sql")
		return
	}
	if stdin {
		queries = append(queries, input.text())
	}
	a.streams = stdin
	a.far = tool != "sqlite3" && (far || filed && !named || a.sent != nil && a.sent(named))
	// A throwaway SQLite main database is not durable. An ATTACH can
	// still put persistent tables in reach of the same invocation.
	if a.strictSQL && tool == "sqlite3" && (memory || position == 0) && !slices.ContainsFunc(queries, func(q string) bool {
		return strings.Contains(strings.ToUpper(q), "ATTACH")
	}) {
		return
	}
	if a.strictSQL && slices.ContainsFunc(queries, dropsDatabase.MatchString) && (far || filed && !named ||
		slices.ContainsFunc(queries, leaves) || a.sent != nil && a.sent(named)) {
		a.loss("sql") // a name made for tests counts only where the tests run
		return
	}
	if a.strictSQL && tool == "psql" {
		queries = oneSession(queries)
	}
	for _, query := range queries {
		if a.strictSQL && strings.Contains(query, `\gexec`) && writesSQL.MatchString(query) {
			a.loss("sql")
			continue
		}
		switch sqlLoss(query, tool, a.strictSQL) {
		case sqlRemoval:
			a.loss("sql")
		case sqlEveryRow:
			a.loss(ruleRows)
		default:
			a.review("sql")
		}
	}
}

var (
	dropsDatabase = regexp.MustCompile(`(?i)\bdrop\s+database\b`)
	connects      = regexp.MustCompile(`\\c(?:onnect)?(?:[ \t]+([^\n]*))?(?:\n|$)`)
)

// leaves reports a \connect that may go to another server: with more than a name.
func leaves(query string) bool {
	return slices.ContainsFunc(connects.FindAllStringSubmatch(query, -1), func(to []string) bool {
		return len(strings.Fields(to[1])) > 1 || strings.ContainsAny(to[1], "=:")
	})
}

// oneSession puts the texts of several psql -c together, since a transaction goes on from
// one to the next: only when all of them can be read, for reading stops at what is not
// known.
func oneSession(queries []string) []string {
	var statements []string
	if slices.ContainsFunc(queries, connects.MatchString) {
		return queries // a new connection leaves the transaction behind
	}
	for _, query := range queries {
		if !strings.HasPrefix(strings.TrimSpace(query), `\`) {
			statements = append(statements, query)
		}
	}
	all := strings.Join(statements, "\n;\n")
	if len(statements) < 2 || sqlLoss(all+"\n;\nCOMMIT;\nDROP TABLE last", "psql", true) != sqlRemoval || sqlLoss(all, "psql", true) != sqlNoLoss {
		return queries
	}
	return []string{all}
}
