package main

import (
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
)

// SQL that a program hands a database itself, through a driver or an ORM, where no client
// runs that could be asked: the code is typed into the command, sits in a file, or is
// written to one on the way. Only a database on another machine counts, and only when the
// code or the command says so.

const (
	inPlace = "hovx"    // stands for what the code fills in
	longest = 64 << 10  // of one call
	most    = 256 << 10 // of one file
)

var (
	// The calls that hand SQL over: cursor.execute(...), pool.query(...), $db->exec(...), and
	// Ruby's conn.exec "..." and JavaScript's sql`...` without a bracket.
	handsOver = regexp.MustCompile("(?:(?:\\.|->|::)\\$?(?:execute\\w*|exec|exec_\\w+|query\\w*|unsafe|raw|run|none|any|fetch\\w*|multi_query|real_query|prepare|statement|unprepared|delete|update|select_all|select_values)|\\b(?:mysqli_query|pg_query|pg_send_query|execute_batch|execute_values|sql|execute))\\s*[(\"'`<]|\\$(?:execute|query)Raw\\s*`|\\bDB\\s*<<\\s*[\"'<]|\\bsend\\(\\s*:(?:exec\\w*|query)\\s*,\\s*[\"']")
	// What each language fills into a text: ${x}, #{x}, {x}, %s, $x and the :x of a driver.
	fillsIn = regexp.MustCompile(`[$#]?\{[^{}]*\}|%\(\w+\)s|%s|\$\w+`)
	bound   = regexp.MustCompile(`([^:\w]):[A-Za-z_]\w*`)
	// A statement with something the code adds where a condition can stand.
	mayNarrow = regexp.MustCompile(`(?i)(\bdelete\s+from\s+\S+|\bupdate\b[^;]*?[^\s=(,;])\s+` + inPlace + `\b`)
	ownName   = regexp.MustCompile(`^\$?[A-Za-z_][\w.]*$`)
	hereText  = regexp.MustCompile(`^<<[<~-]?\s*["']?([A-Za-z_]\w*)["']?[^\n]*\n`)
	sqlFile   = regexp.MustCompile(`(?i)^[^\s'"]+\.sql$`)

	// The server that code names, host="db.example.com", and the one it takes when the
	// environment names none: process.env.HOST || "...", ENV.fetch("PGHOST", "...").
	hostGiven = regexp.MustCompile(`\bhost(?:name|addr)?["']?\s*(?:=>|[:=])\s*["']([\w.-]+)["']`)
	hostElse  = regexp.MustCompile(`\bhost(?:name|addr)?["']?\s*(?:=>|[:=])\s*(?:[\w.$]*\(\s*["']\w+["']\s*,\s*|[\w.$\[\]"']+\s*(?:\|\||\?\?|\?:|\bor\b)\s*)["']([\w.-]+)["']`)
	hostInDSN = regexp.MustCompile(`(?:^|[\s:;])host(?:addr)?\s*=\s*([\w.-]+)`)
	dataURL   = regexp.MustCompile(`(?i)\b(?:postgres(?:ql)?|mysql2?|mariadb|cockroachdb|sqlserver|mssql|mongodb)(?:\+\w+)?://[^\s"'<>` + "`" + `]+`)
	urlElse   = regexp.MustCompile(`(?:environ\.get|getenv|ENV\.fetch)\(\s*["']\w+["']\s*,\s*$|(?:\|\||\?\?|\?:|\bor)\s*$`)
	// A connection to something that is no database of this kind.
	otherServer = regexp.MustCompile(`(?i)\b\w*(?:redis|memcache|smtp|amqp|rabbit|kafka)\w*\s*\([^()]*\)`)
	// The same in what the command sets.
	hostSet   = regexp.MustCompile(`(?i)\b\w*HOST=["']?([\w.-]+)`)
	urlOfProd = regexp.MustCompile(`(?i)\b\w*(?:DATABASE|DB|POSTGRES|PG|MYSQL)\w*=["']?\$\{?\w*(?:PROD|LIVE)(?:_|\b|UCTION)`)

	// A driver or an ORM for a database server. Without one, code that talks SQL talks to a
	// file of its own, or to something the command says is production.
	drives = regexp.MustCompile(`\b(?:import|from|require|require_once|use)\b[\s("']*(?:[\w., ]*[\s,.])?@?(?:psycopg\w*|asyncpg|aiopg|pg8000|sqlalchemy|sqlmodel|peewee|django|pymysql|MySQLdb|aiomysql|mysql2?|mariadb|pymongo|mongodb|mongoose|pg|pg-[\w-]+|postgres|neondatabase|vercel/postgres|prisma|knex|sequelize|typeorm|drizzle-orm|kysely|slonik|sequel|active_record|DBI)\b` +
		`|\bnew\s+(?:PDO|mysqli)\b|\b(?:pg_connect|mysqli_connect)\(|\bPG(?:\.connect|::Connection)|\bActiveRecord::Base\b|\bSequel\.connect\b|\bBun\.(?:sql|SQL)\b`)
	inFile    = regexp.MustCompile(`(?i)sqlite|duckdb`)
	mysqlCode = regexp.MustCompile(`(?i)\b(?:pymysql|mysql\w*|mariadb)\b`)
	takesBack = regexp.MustCompile(`(?i)(?:\.|->)rollback\b|ActiveRecord::Rollback`)
	stays     = regexp.MustCompile(`(?i)commit|\b(?:except|catch|rescue|with)\b`)
)

// quiet gives code with its comments taken out, and what its texts say when words is false.
// Everything stays where it was.
func quiet(code string, hash, words bool) string {
	out := []byte(code)
	for i := 0; i < len(code); {
		end := skipped(code, i, hash)
		if end == i {
			i++
			continue
		}
		mark, by := code[i], byte(' ')
		if text := strings.IndexByte("\"'`", mark) >= 0; text && words {
			i = end
			continue
		} else if text {
			by = 'x'
		}
		for j := i; j < end; j++ {
			if by == ' ' && out[j] != '\n' || by == 'x' && (out[j] == '_' || out[j] >= '0' && out[j] <= '9' || out[j]|0x20 >= 'a' && out[j]|0x20 <= 'z') {
				out[j] = by
			}
		}
		i = end
	}
	return string(out)
}

// spoken is what an expression gives when it runs, as far as the code writes it out.
func spoken(expression string, hash bool) (text string, any bool) {
	var b strings.Builder
	for i := 0; i < len(expression); {
		if m := heredoc(expression[i:]); m != nil {
			body, mark := expression[i+m[1]:], expression[i+m[2]:i+m[3]]
			if end := regexp.MustCompile(`(?m)^\s*` + mark + `\b`).FindStringIndex(body); end != nil {
				b.WriteString(body[:end[0]])
				return b.String(), true
			}
		}
		end := skipped(expression, i, hash)
		if end > i {
			if body, ok := bareText(expression[i:end]); ok {
				b.WriteString(body)
				any = true
			}
			i = end
			continue
		}
		c := expression[i]
		if c != '$' && c != '_' && (c|0x20 < 'a' || c|0x20 > 'z') {
			i++
			continue
		}
		from := i
		for i < len(expression) && (expression[i] == '$' || expression[i] == '_' || expression[i] == '.' || expression[i]|0x20 >= 'a' && expression[i]|0x20 <= 'z' || expression[i] >= '0' && expression[i] <= '9') {
			i++
		}
		before, after := strings.TrimRight(expression[:from], " \t\n"), strings.TrimLeft(expression[i:], " \t\n")
		joined := strings.HasSuffix(before, "+") || strings.HasPrefix(after, "+") || !hash && (strings.HasSuffix(before, ".") || strings.HasPrefix(after, "."))
		if joined && !(i < len(expression) && strings.IndexByte("\"'`", expression[i]) >= 0) {
			b.WriteString(" " + inPlace + " ")
		}
	}
	return b.String(), any
}

// heredoc finds the mark of a here-document that starts here: <<~SQL, or PHP's <<<SQL.
func heredoc(code string) []int {
	if code[0] != '<' {
		return nil
	}
	return hereText.FindStringSubmatchIndex(code)
}

// spliced is the code that texts have in them: "gone: #{User.delete_all}", f"{db.execute(...)}".
func spliced(code string, hash bool) string {
	var all strings.Builder
	for i := 0; i < len(code); {
		end := skipped(code, i, hash)
		if end == i {
			i++
			continue
		}
		has := "" // what code starts with in a text of this kind
		before := strings.ToLower(code[max(0, i-2):i])
		switch marked := strings.HasSuffix(before, "f") || strings.HasSuffix(before, "fr"); {
		case hash && marked && (code[i] == '"' || code[i] == '\''):
			has = "{"
		case hash && code[i] == '"' && !strings.HasPrefix(code[i:], `"""`):
			has = "#{"
		case !hash && code[i] == '`':
			has = "${"
		}
		for from := i; has != ""; {
			at := strings.Index(code[from:end], has)
			if at < 0 {
				break
			}
			from += at + len(has)
			if inner := expression(code[from:end], hash); strings.ContainsAny(inner, ".(") {
				all.WriteString("\n" + inner)
			}
		}
		i = end
	}
	return all.String()
}

// bareText takes the quotes off a text.
func bareText(text string) (string, bool) {
	for _, mark := range []string{`"""`, "'''", `"`, "'", "`"} {
		if strings.HasPrefix(text, mark) {
			return escaped.Replace(strings.TrimSuffix(text[len(mark):], mark)), true
		}
	}
	return "", false
}

// statements gives the SQL that code hands to a database, in the order it stands there, and
// the files it reads some from. What a name stands for is looked up where it is set.
func statements(code string, hash bool) (all, files []string) {
	bare := quiet(code, hash, true)
	add := func(text string) { all = append(all, text) }
	// reads notes a file of SQL that an expression names: readFileSync("wipe.sql", "utf8").
	reads := func(expression string) (does bool) {
		for i := 0; i < len(expression); {
			end := skipped(expression, i, hash)
			if text, ok := bareText(expression[i:max(i, end)]); ok && sqlFile.MatchString(text) {
				files, does = append(files, text), true
			}
			i = max(end, i+1)
		}
		return does
	}
	known := map[string]bool{}
	var set func(name string, deep int)
	set = func(name string, deep int) {
		if known[name] || len(known) > 20 || deep > 2 {
			return
		}
		known[name] = true
		at := regexp.QuoteMeta(strings.TrimPrefix(name, "$"))
		var found []string
		built := false
		outside(bare, hash, regexp.MustCompile(`\$?\b`+at+`\s*(?::\s*\w+\s*)?(?:=|\+=|\.=|<<)\s*[^=\s]`), func(start, end int) {
			built = built || strings.ContainsAny(bare[start:end-1], "+.<")
			value := expression(bare[end-1:], hash)
			if strings.HasPrefix(value, "[") || strings.HasPrefix(value, "(") || strings.HasPrefix(value, "{") {
				for _, part := range arguments(value[1:], hash) {
					if text, any := spoken(part, hash); any {
						found = append(found, text)
					}
				}
				return
			}
			if reads(value) {
				return
			}
			if text, any := spoken(value, hash); any {
				found = append(found, text)
			} else if value = strings.TrimSpace(value); ownName.MatchString(value) {
				set(value, deep+1)
			}
		})
		for _, text := range found {
			if built { // more is put behind it later
				text += " " + inPlace
			}
			add(text)
		}
		// for sql in STATEMENTS, for (const sql of [...]), foreach ($all as $sql), ALL.each do |sql|
		for _, pattern := range []string{`\bfor\s*\(?\s*(?:const|let|var)?\s*` + at + `\s+(?:in|of)\s+`, `\|\s*` + at + `\s*\|`, `\bas\s+\$` + at + `\b`} {
			outside(bare, hash, regexp.MustCompile(pattern), func(start, end int) {
				from := strings.TrimLeft(bare[end:], " ")
				if strings.HasPrefix(bare[start:], "|") || strings.HasPrefix(bare[start:], "as") {
					line := bare[strings.LastIndexByte(bare[:start], '\n')+1 : start]
					from = strings.TrimLeft(line[strings.IndexByte(line, '(')+1:], " ")
				}
				if strings.HasPrefix(from, "[") || strings.HasPrefix(from, "(") {
					for _, part := range arguments(from[1:], hash) {
						if text, any := spoken(part, hash); any {
							add(text)
						}
					}
				} else if of := regexp.MustCompile(`^\$?\w+`).FindString(from); of != "" {
					set(of, deep+1)
				}
			})
		}
	}
	calls, read := 0, 0
	outside(bare, hash, handsOver, func(start, end int) {
		if calls++; calls > 2000 {
			return
		}
		var args []string
		reach := longest
		if read > 1<<20 { // many calls, each with much behind it
			reach = 1 << 10
		}
		if rest := bare[end:min(len(bare), end+reach)]; bare[end-1] == '(' {
			args = argumentsIn(rest, hash, longest)
			read += len(strings.Join(args, ""))
		} else {
			args = []string{expression(bare[end-1:end]+rest, hash)}
			read += len(args[0])
		}
		for i, arg := range args[:min(len(args), 2)] {
			if reads(arg) {
				return
			}
			text, any := spoken(arg, hash)
			if name := strings.TrimSpace(arg); any {
				add(text)
			} else if ownName.MatchString(name) {
				if set(name, 0); i == 0 && len(args) > 1 && !strings.HasPrefix(name, "$") && len(all) > 0 {
					return
				}
				continue
			}
			return
		}
	})
	return all, files
}

// expression is the text up to the end of the statement it stands in.
func expression(code string, hash bool) string {
	code = code[:min(len(code), longest)]
	depth := 0
	for i := 0; i < len(code); {
		if m := heredoc(code[i:]); m != nil {
			mark := code[i+m[2] : i+m[3]]
			if end := regexp.MustCompile(`(?m)^\s*` + mark + `\b`).FindStringIndex(code[i+m[1]:]); end != nil {
				return code[:i+m[1]+end[1]]
			}
		}
		if end := skipped(code, i, hash); end > i {
			i = end
			continue
		}
		switch code[i] {
		case '(', '[', '{':
			depth++
		case ')', ']', '}':
			if depth--; depth < 0 {
				return code[:i]
			}
		case ';':
			if depth == 0 {
				return code[:i]
			}
		case '\n':
			rest := strings.TrimLeft(code[i:], " \t\r\n")
			before := strings.TrimRight(code[:i], " \t\r")
			if depth == 0 && !strings.HasPrefix(rest, "+") && !strings.HasPrefix(rest, ".") && !strings.HasSuffix(before, "+") && !strings.HasSuffix(before, `\`) && !strings.HasSuffix(before, ".") {
				return code[:i]
			}
		}
		i++
	}
	return code
}

// sqlIn gives the SQL that code hands a database to remove a table, a column or its rows, or to
// overwrite a value in every row, and which of the two. in gives the text of a file of SQL.
func sqlIn(code string, hash bool, in func(file string) []string) (string, loss) {
	tool := "psql"
	if mysqlCode.MatchString(code) {
		tool = "mysql"
	}
	all, files := statements(code, hash)
	for _, file := range files {
		for _, text := range in(file) {
			if does := sqlLoss(text, tool, true); does != sqlNoLoss {
				return file, does
			}
		}
	}
	for i, text := range all {
		text = bound.ReplaceAllString(fillsIn.ReplaceAllString(text, inPlace), "$1"+inPlace)
		all[i] = mayNarrow.ReplaceAllString(text, "$1 WHERE "+inPlace)
	}
	// All of them one after the other: a temporary table, or BEGIN ... ROLLBACK, makes some of
	// them harmless. The last one shows that they were read to the end.
	once := all
	if stays.MatchString(quiet(code, hash, false)) { // a ROLLBACK is for when it fails
		once = slices.DeleteFunc(slices.Clone(all), func(text string) bool { return strings.EqualFold(strings.Trim(text, "; \n"), "rollback") })
	}
	together := strings.Join(once, "\n;\n") + "\n;\n"
	if sqlLoss(together, tool, true) == sqlNoLoss && sqlLoss(together+"COMMIT;\nDROP TABLE last", tool, true) == sqlRemoval {
		return "", sqlNoLoss
	}
	for _, text := range all {
		if does := sqlLoss(text, tool, true); does != sqlNoLoss {
			return strings.Join(strings.Fields(strings.ReplaceAll(text, inPlace, "...")), " "), does
		}
	}
	return "", sqlNoLoss
}

// servers tells which database servers code names itself: one on this machine, one on another,
// and the one it falls back on when the environment names none.
func servers(code string, hash bool) (near, far, orNear, orFar bool) {
	code = otherServer.ReplaceAllString(quiet(code, hash, true), "")
	names := func(host string, otherwise bool) {
		if host == "" || strings.Contains(host, inPlace) {
			return
		}
		switch here := nearby(host); {
		case otherwise:
			here = here || !strings.Contains(host, ".") // the name of a container
			orNear, orFar = orNear || here, orFar || !here
		default:
			near, far = near || here, far || !here
		}
	}
	for _, m := range hostGiven.FindAllStringSubmatch(code, -1) {
		names(m[1], false)
	}
	for _, m := range hostElse.FindAllStringSubmatch(code, -1) {
		names(m[1], true)
	}
	for i := 0; i < len(code); {
		end := skipped(code, i, hash)
		if end == i {
			i++
			continue
		}
		body, _ := bareText(code[i:end])
		text := fillsIn.ReplaceAllString(body, inPlace)
		otherwise := urlElse.MatchString(code[max(0, i-80):i])
		if strings.Contains(text, "dbname") || strings.Contains(text, "sql:") {
			for _, m := range hostInDSN.FindAllStringSubmatch(text, -1) {
				names(m[1], otherwise)
			}
		}
		for _, url := range dataURL.FindAllString(text, -1) {
			_, host, _ := strings.Cut(url, "://")
			if end := strings.IndexAny(host, "/?#"); end >= 0 {
				host = host[:end]
			}
			names(itsPort.ReplaceAllString(host[strings.LastIndex(host, "@")+1:], ""), otherwise)
		}
		i = end
	}
	return near, far, orNear, orFar
}

// reachesOut reports that code goes to a database on another machine. What the command sets counts
// before what the code falls back on. Code with one here too may only read from the other.
// named: the addresses in it are ones it goes to, and not what a test looks at. one: the program,
// which is a part of code. from: the setting in a file that says so, when it is one.
func (d *decider) reachesOut(run running, one program, code string, hash, named bool) (out bool, from string) {
	if d.remotely() {
		return true, ""
	}
	var near, far, orNear, orFar bool
	if named {
		near, far, orNear, orFar = servers(code, hash)
	}
	if near || far {
		return !near, ""
	}
	set := strings.Replace(run.set, one.text, "", 1)
	hosts := hostSet.FindAllStringSubmatch(set, -1)
	switch {
	case atProduction(set) || hostedURL(set) || urlOfProd.MatchString(set) ||
		slices.ContainsFunc(hosts, func(m []string) bool { return !nearby(m[1]) }):
		return true, ""
	case len(hosts) > 0 || databaseURL.MatchString(set):
		return false, ""
	}
	if named {
		if is := d.codeEnv(run.cwd, one.in, strings.Replace(d.typed, one.text, "", 1), code, hash, strings.HasPrefix(run.name, "python")); is.near || is.far {
			return !is.near, is.from
		}
	}
	return !orNear && (orFar || d.goesAway(run, false)), ""
}

// runsAs is what runs a file that a command starts by its own name.
var runsAs = map[string]string{".py": "python3", ".js": "node", ".mjs": "node", ".cjs": "node", ".ts": "node", ".mts": "node", ".rb": "ruby", ".php": "php"}

// program is the text of one, the folder it is in, and whether it is a test.
type program struct {
	text, in string
	test     bool
}

var isTest = regexp.MustCompile(`(?i)(?:^|/)(?:tests?|specs?|__tests__)/|(?:^|/)test_|[._-](?:test|spec)\.\w+$`)

// codeFiles gives the code an interpreter is told to run from a file: python3 scripts/reset.py,
// python3 -m scripts.reset, node --env-file .env reset.js, cat reset.py | python3.
func (d *decider) codeFiles(run running, input shellInputData) (all []program) {
	if run.away || run.boxed || d.away {
		return nil
	}
	read := func(file string) []program {
		for _, text := range d.fileTexts(run.cwd, file) {
			if !migrates.MatchString(file) {
				all = append(all, program{text, filepath.Dir(file), isTest.MatchString(file)})
			}
		}
		return all
	}
	// Its options with a value, and those that only have the file looked at.
	valued, looks := []string{"-r", "--require", "--import", "--loader", "--env-file", "-C", "--conditions", "-I"}, regexp.MustCompile(`^(?:--check|-c)$`)
	switch run.name {
	case "ruby", "perl":
		looks = regexp.MustCompile(`^-\w*c\w*$`)
	case "php":
		valued, looks = []string{"-d", "-c"}, regexp.MustCompile(`^(?:-l|--syntax-check)$`)
	case "node", "nodejs", "bun", "tsx", "ts-node":
	default:
		valued, looks = []string{"-W", "-X"}, regexp.MustCompile(`^$`)
	}
	args := d.spelled(run)
	if slices.Contains(args, "--help") || len(args) > 0 && args[len(args)-1] == "-h" {
		return nil
	}
	if run.file != "" && runsAs[filepath.Ext(run.file)] == run.name {
		args = []string{run.file}
	}
	for len(args) > 0 {
		if _, rest, ok := valueOption(args, valued...); ok {
			args = rest
			continue
		}
		arg := args[0]
		if args = args[1:]; arg == "-m" && len(args) > 0 && strings.HasPrefix(run.name, "python") {
			return read(strings.ReplaceAll(args[0], ".", "/") + ".py")
		}
		if looks.MatchString(arg) {
			return nil
		}
		if strings.HasPrefix(arg, "-") && arg != "-" || arg == "run" || arg == "watch" {
			continue
		}
		if !scriptFiles[filepath.Ext(arg)] {
			return nil
		}
		return read(arg)
	}
	for _, file := range d.streamed(input) {
		if scriptFiles[filepath.Ext(file)] {
			read(file)
		}
	}
	return all
}

var (
	ownModule = regexp.MustCompile(`\b(?:require\(|from|import\(?|require_relative)\s*["'](\.{0,2}/?[\w./-]+)["']`)
	pyModule  = regexp.MustCompile(`(?:^|[\n;])\s*(?:from|import)\s+\.*([\w.]+)`)
)

// loads reports code that loads a driver itself, and not in a text that it holds.
func loads(code string, hash bool) (does bool) {
	outside(code, hash, drives, func(int, int) { does = true })
	return does
}

// importsDriver gives a file of the project's own that the code imports and that loads a driver:
// const db = require("./web/db"), from app.db import connection.
func (d *decider) importsDriver(cwd string, code program, hash bool) (found string) {
	var names []string
	for _, m := range ownModule.FindAllStringSubmatch(code.text, 20) {
		for _, end := range []string{"", ".js", ".ts", ".mjs", ".cjs", ".mts", ".rb", "/index.js", "/index.ts"} {
			names = append(names, m[1]+end)
		}
	}
	for _, m := range pyModule.FindAllStringSubmatch(code.text, 20) {
		at := strings.ReplaceAll(m[1], ".", "/")
		names = append(names, at+".py", at+"/__init__.py")
	}
	for _, name := range names {
		texts := d.fileTexts(cwd, filepath.Join(code.in, name))
		if len(texts) == 0 && code.in != "" {
			texts = d.fileTexts(cwd, name)
		}
		if i := slices.IndexFunc(texts, func(text string) bool { return loads(text, hash) }); i >= 0 {
			return texts[i]
		}
	}
	return ""
}

// driver refuses code that empties a table of a database on another machine.
func (d *decider) driver(st *syntax.Stmt, run running, sh *shell) {
	hash := hashed(run.name)
	all := []program{{d.code(st, run, sh, hash), "", false}}
	if all[0].text == "" {
		all = d.codeFiles(run, d.input(st, sh))
	}
	if slices.ContainsFunc(d.spelled(run), func(arg string) bool { return strings.HasPrefix(arg, "--dry") && !strings.HasSuffix(arg, "=false") }) {
		return
	}
	for _, one := range all {
		code := one.text
		connects := code // what opens the connection, and says where to
		if !loads(code, hash) {
			if one.test || inFile.MatchString(code) || !handsOver.MatchString(code) {
				continue
			}
			if connects = d.importsDriver(run.cwd, one, hash); connects == "" {
				continue
			}
			connects = code + "\n" + connects
		}
		call, does := emptied(code, hash, func(file string) []string { return d.sqlTexts(run.cwd, file) })
		if does == sqlNoLoss {
			continue
		}
		out, from := d.reachesOut(run, one, connects, hash, !one.test)
		if !out {
			continue
		}
		if bare := quiet(code, hash, false); takesBack.MatchString(bare) && !stays.MatchString(bare) {
			continue // tried out, and taken back
		}
		where := "the database this code goes to is on another machine"
		if from != "" {
			where += " (" + from + ")"
		}
		d.takesAll(call, does, where)
		return
	}
}

// takesAll refuses a call or a statement for what it does to every row of a hosted database.
func (d *decider) takesAll(call string, does loss, where string) {
	if len(call) > 100 {
		call = call[:100] + "..."
	}
	if does == sqlEveryRow {
		d.refuse(answer{Rule: ruleRows}, refused,
			"`"+call+"` overwrites that column in every row, "+where+", and nothing keeps the old values.",
			"If every row is meant, say so in the statement: UPDATE ... WHERE true, or .filter(pk__isnull=False).update(...).")
		return
	}
	d.refuse(answer{Rule: ruleDatabase, Fixed: true}, refused, "`"+call+"` removes a table, a column or all its rows, and "+where+".", askFirst)
}

// migrates knows a file of a project's migrations, which are meant to change tables.
var migrates = regexp.MustCompile(`(?i)(?:^|/)(?:[\w-]*[_-])?(?:migrate|migrations?)/|migrat[^/]*$`)

// streamed names the files that a program reads whole on its standard input: < file, and
// cat file |.
func (d *decider) streamed(input shellInputData) []string {
	if input.pipe != nil {
		if from, ok := input.pipe.Cmd.(*syntax.CallExpr); !ok || len(from.Args) == 0 || from.Args[0].Lit() != "cat" {
			input.pipe = nil
		}
	}
	return d.readFrom(input)
}

// sqlTexts gives a file of SQL, unless it is a migration.
func (d *decider) sqlTexts(cwd, file string) []string {
	if migrates.MatchString(file) || !filepath.IsAbs(file) && migrates.MatchString(filepath.Base(cwd)+"/") {
		return nil
	}
	return d.fileTexts(cwd, file)
}
