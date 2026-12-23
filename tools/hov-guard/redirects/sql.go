package main

import (
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"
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

const removesData = "The database client was given a DROP, TRUNCATE or unfiltered DELETE. Check the target and its backup before removing data."

// Ask only the SQL consumer about this invocation. In particular, neither
// an unknown input nor an unrelated Docker loss is grounds for refusal.
func (d *decider) database(run running, input shellInputData) {
	if run.piped { // xargs consumes the input itself and builds a new argv.
		return
	}
	args := make([]string, len(run.args))
	for i, arg := range run.args {
		args[i] = dynamic
		if arg.known && !arg.all {
			args[i] = arg.text
		}
	}
	a := assessment{strictSQL: true}
	if tool := dockerLike[run.name]; tool != "" {
		a.docker(tool, args, input)
	} else {
		a.sql(run.name, args, input)
	}
	d.lost(a)
	d.served(run, a.inside, a.fed, d.away)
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
	for len(args) > 0 {
		arg := args[0]
		if arg == "--" && tool != "sqlite3" {
			// Further operands are not query options. Keep previous actions.
			break
		}
		if arg == dynamic && a.strictSQL && tool != "sqlite3" {
			// The address of the database, mostly. Options in a variable are not read.
			args = args[1:]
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
					memory = arg == ":memory:" || arg == ""
				} else {
					queries = append(queries, arg)
					stdin = false
				}
			}
			position++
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
				}
				args, stdin = rest, false
				continue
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
			args = args[1:] // any other option with its value attached
			continue
		}
		a.review("sql")
		return
	}
	if stdin {
		queries = append(queries, input.text())
	}
	// A throwaway SQLite main database is not durable. An ATTACH can
	// still put persistent tables in reach of the same invocation.
	if a.strictSQL && tool == "sqlite3" && (memory || position == 0) && !slices.ContainsFunc(queries, func(q string) bool {
		return strings.Contains(strings.ToUpper(q), "ATTACH")
	}) {
		return
	}
	for _, query := range queries {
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
