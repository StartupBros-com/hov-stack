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

const inPlace = "hovx" // stands for what the code fills in

var (
	// What each language fills into a text: ${x}, #{x}, {x}, %s, $x and the :x of a driver.
	fillsIn = regexp.MustCompile(`[$#]?\{[^{}]*\}|%\(\w+\)s|%s|\$\w+`)
	bound   = regexp.MustCompile(`([^:\w]):[A-Za-z_]\w*`)
	// A condition that is put behind a statement later, or a value at the end that may be one.
	condition = regexp.MustCompile(`(?i)^\s*(?:where|and|limit)\b`)
	openEnd   = regexp.MustCompile(`[^\s=(,]\s+` + inPlace + `\s*;?\s*$`)
	// What puts another piece behind a text, and a piece that is not written out.
	joinedBy = regexp.MustCompile(`^\s*(?:\+|\\\n|\.(?:\s*["'$]))`)
	pieceOf  = regexp.MustCompile(`^[\w$.>-]+(?:\([^()]*\)|\[[^\[\]]*\])?`)
	quoteOf  = regexp.MustCompile("^[rRfFbBuU]{0,2}[\"'`]")

	// The server that code names: host="db.example.com", host: process.env.HOST || "...",
	// ENV.fetch("PGHOST", "..."), and host=... in the text of an address.
	hostGiven = regexp.MustCompile(`\bhost(?:name|addr)?["']?\s*(?:=>|[:=])\s*(?:[\w.$]*\(\s*["']\w+["']\s*,\s*|[\w.$\[\]"']+\s*(?:\|\||\?\?|\bor\b)\s*)?["']([\w.-]+)["']`)
	hostInDSN = regexp.MustCompile(`(?:^|[\s:;])host(?:addr)?\s*=\s*([\w.-]+)`)
	dataURL   = regexp.MustCompile(`(?i)\b(?:postgres(?:ql)?|mysql2?|mariadb|cockroachdb|sqlserver|mssql|mongodb)(?:\+\w+)?://[^\s"'<>` + "`" + `]+`)
	readsEnv  = regexp.MustCompile(`\bos\.environ|\bgetenv\(|\bprocess\.env\b|\bENV(?:\[|\.fetch)|\$_ENV\b|\bdjango\b|\bdotenv\b|\bimport\.meta\.env\b`)
	// A driver or an ORM for a database server. An address and some SQL are test data without one.
	drives = regexp.MustCompile(`\b(?:import|from|require|require_once|use)\b[\s("']*(?:[\w., ]*[\s,.])?@?(?:psycopg\w*|asyncpg|aiopg|pg8000|sqlalchemy|sqlmodel|peewee|django|pymysql|MySQLdb|aiomysql|mysql2?|mariadb|pymongo|mongodb|mongoose|pg|pg-[\w-]+|postgres|neondatabase|vercel/postgres|prisma|knex|sequelize|typeorm|drizzle-orm|kysely|slonik|sequel|active_record|DBI)\b` +
		`|\bnew\s+(?:PDO|mysqli)\b|\b(?:pg_connect|mysqli_connect)\(|\bPG(?:\.connect|::Connection)|\bActiveRecord::Base\b|\bSequel\.connect\b|\bBun\.(?:sql|SQL)\b`)
	mysqlCode = regexp.MustCompile(`(?i)mysql|mariadb`)
	undone    = regexp.MustCompile(`(?i)\brollback\b`)
	committed = regexp.MustCompile(`(?i)commit`)
)

// literalText is a text that code writes out. open: more may be put behind it.
type literalText struct {
	text string
	open bool
}

// texts gives what code writes out in quotes, outside comments. Pieces that are put together
// where they stand are one.
func texts(code string, hash bool) (found []literalText) {
	for i := 0; i < len(code); {
		end := skipped(code, i, hash)
		if end == i {
			i++
			continue
		}
		body, ok := bareText(code[i:end])
		if i = end; !ok {
			continue
		}
		one := literalText{text: body}
		for {
			rest := strings.TrimLeft(code[i:], " \t\r\n")
			if m := joinedBy.FindString(code[i:]); m != "" {
				rest = strings.TrimLeft(code[i+strings.IndexAny(m, "+.\\")+1:], " \t\r\n")
			} else if !hash || !quoteOf.MatchString(rest) { // Python and Ruby need nothing in between
				break
			}
			from := len(code) - len(rest)
			if start := quoteOf.FindString(rest); start != "" {
				from += len(start) - 1
				if i = skipped(code, from, hash); i == from { // a mark that opens no text here
					break
				}
				more, _ := bareText(code[from:i])
				one.text += more
			} else if piece := pieceOf.FindString(rest); piece != "" {
				one.text, one.open, i = one.text+" "+inPlace+" ", true, from+len(piece)
			} else {
				break
			}
		}
		found = append(found, one)
	}
	return found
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

// sqlIn gives the SQL in code that removes a table, a column or its rows, or that overwrites a
// value in every row, and which of the two.
func sqlIn(code string, hash bool) (string, loss) {
	tool := "psql"
	if mysqlCode.MatchString(code) {
		tool = "mysql"
	}
	if undone.MatchString(code) && !committed.MatchString(undone.ReplaceAllString(code, "")) {
		return "", sqlNoLoss // tried out, and taken back
	}
	all := texts(code, hash)
	narrowed := slices.ContainsFunc(all, func(one literalText) bool { return condition.MatchString(one.text) })
	var made []string
	for _, one := range all {
		sql := bound.ReplaceAllString(fillsIn.ReplaceAllString(one.text, inPlace), "$1"+inPlace)
		does := sqlLoss(sql, tool, true, made...)
		made = append(made, creates(sql)...)
		first := strings.ToUpper(strings.TrimSpace(sql))
		if does == sqlNoLoss || narrowed && !strings.HasPrefix(first, "DROP") && !strings.HasPrefix(first, "TRUNCATE") {
			continue
		}
		if does == sqlEveryRow && (one.open || openEnd.MatchString(sql)) {
			continue
		}
		return strings.Join(strings.Fields(strings.ReplaceAll(sql, inPlace, "...")), " "), does
	}
	return "", sqlNoLoss
}

// servers tells which database servers code names itself: one on this machine, one on another.
func servers(code string, hash bool) (near, far bool) {
	names := func(host string) {
		if host != "" && !strings.Contains(host, inPlace) {
			near, far = near || nearby(host), far || !nearby(host)
		}
	}
	for _, m := range hostGiven.FindAllStringSubmatch(code, -1) {
		names(m[1])
	}
	for _, one := range texts(code, hash) {
		text := fillsIn.ReplaceAllString(one.text, inPlace)
		if strings.Contains(text, "dbname") || strings.Contains(text, "sql:") {
			for _, m := range hostInDSN.FindAllStringSubmatch(text, -1) {
				names(m[1])
			}
		}
		for _, url := range dataURL.FindAllString(text, -1) {
			_, host, _ := strings.Cut(url, "://")
			if end := strings.IndexAny(host, "/?#"); end >= 0 {
				host = host[:end]
			}
			names(itsPort.ReplaceAllString(host[strings.LastIndex(host, "@")+1:], ""))
		}
	}
	return near, far
}

// codeFile gives the code an interpreter is told to run from a file: python3 scripts/reset.py.
func (d *decider) codeFile(run running) string {
	for _, arg := range d.spelled(run) {
		if strings.HasPrefix(arg, "-") {
			continue
		}
		if !scriptFiles[filepath.Ext(arg)] {
			return ""
		}
		if !filepath.IsAbs(arg) {
			if run.cwd == "" {
				return ""
			}
			arg = filepath.Join(run.cwd, arg)
		}
		text, _ := d.fileText(arg)
		return text
	}
	return ""
}

// driver refuses code that empties a table of a database on another machine.
func (d *decider) driver(st *syntax.Stmt, run running, sh *shell) {
	code := d.code(st, run, sh, hashed(run.name))
	if code == "" {
		code = d.codeFile(run)
	}
	if !drives.MatchString(code) || slices.ContainsFunc(d.spelled(run), func(arg string) bool { return strings.HasPrefix(arg, "--dry") }) {
		return
	}
	hash := hashed(run.name)
	call, does := sqlIn(code, hash)
	if does == sqlNoLoss {
		if call, does = emptied(code, hash); does == sqlNoLoss {
			return
		}
	}
	near, far := servers(code, hash)
	switch {
	case near: // and maybe another one, which it reads from
		return
	case !far:
		set := strings.Replace(run.set, code, "", 1)
		if !(atProduction(set) || hostedURL(set)) || !readsEnv.MatchString(code) {
			if !d.goesAway(run, false) || d.remotely() {
				return
			}
		}
	}
	d.takesAll(call, does, "the database this code goes to is on another machine")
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
