package main

import (
	"path"
	"regexp"
	"slices"
	"strings"
)

// A web framework's own command can empty a whole database without a word of SQL. In a
// development database that is daily work, so it is refused only where the command itself
// says it is about production, or runs on another machine.

// resets lists them: the program, then the words that have to be among its arguments,
// a|b where one of several does.
var resets = [][]string{
	{"prisma", "migrate", "reset"},
	{"prisma", "db", "push", "--force-reset|--accept-data-loss"},
	{"manage.py|django-admin", "flush|reset_db"},
	{"rails|rake", "db:drop|db:drop:all|db:reset|db:purge|db:setup|db:schema:load|db:structure:load|db:migrate:reset|db:truncate_all|db:seed:replant|gitlab:backup:restore"},
	{"artisan", "migrate:fresh|migrate:reset|migrate:refresh|db:wipe"},
	{"console", "doctrine:database:drop|doctrine:schema:drop", "--force"},
	{"alembic", "downgrade", "base"},
	{"sequelize|sequelize-cli", "db:drop|db:migrate:undo:all"},
	{"typeorm", "schema:drop"},
	{"knex", "migrate:rollback", "--all"},
	{"drizzle-kit", "push", "--force"},
	{"mix", "ecto.drop|ecto.reset"},
	{"flyway", "clean"},
	{"liquibase", "drop-all|dropAll"},
}

// consoles run a line of code with the project's database open: the program, and the words
// that start its console.
var consoles = map[string]string{
	"rails": "runner|r|console|c", "gitlab-rails": "runner|r|console|c",
	"manage.py": "shell|shell_plus", "django-admin": "shell|shell_plus", "artisan": "tinker",
}

const everyRow = `(?:\.(?:unscoped|all|in_batches(?:\([^()]*\))?))` // Rails

// emptiesTable knows the calls that take every row of a table: User.delete_all, and not
// User.where(...).delete_all or User.find_each { |u| u.destroy if u.spam? }.
var emptiesTable = regexp.MustCompile(strings.Join([]string{
	`\b[A-Z]\w*` + everyRow + `*\.(?:delete|destroy)_all\b`,
	// A class has a small letter in its name, and a constant that holds a list has none.
	`\b[A-Z][A-Z0-9]*[a-z]\w*` + everyRow + `*(?:\.(?:find_each|each|each_record|map)|\.in_batches)` +
		`(?:\s*\(\s*&:(?:delete|destroy)\b|\s*(?:\([^()]*\))?\s*(?:\{|do\b)\s*(?:\|\w+\|[;\s]*)?\w+\.(?:delete|destroy)(?:_all)?!?(?:\(\))?\s*(?:[;\n][^{}]*)?(?:\}|end\b))`,
	`\bconnection\.(?:truncate|truncate_tables|drop_table)\b`,
	// Django and SQLAlchemy
	`\.objects\.all\(\)\.(?:_raw_)?delete\(|\bdelete_model\(|\.drop_all\(|\.query\(\w+\)\.delete\(\s*\)`,
	// Prisma, Mongoose, Sequelize, TypeORM and Knex
	`(?:[\w)]\.\w+|\b[A-Z]\w*|\))\.deleteMany\(\s*(?:\{\s*\})?\s*\)|\.sync\(\s*\{[^{}]*\bforce:\s*true|\btruncate:\s*true|\.dropDatabase\(\s*\)|\bknex\(\s*["']\w+["']\s*\)\.(?:del|delete|truncate)\(\s*\)`,
	// Laravel
	`::truncate\(|::(?:query|all)\(\)->(?:each->)?(?:delete|truncate)\(|\btable\(\s*["'][\w.]+["']\s*\)->(?:delete|truncate)\(|\bSchema::drop\w*\(`,
}, "|"))

// fillsTable knows the calls that overwrite a value in every row.
var fillsTable = regexp.MustCompile(`\b[A-Z][A-Z0-9]*[a-z]\w*` + everyRow + `*\.update_all\b|\.objects(?:\.all\(\))?\.update\(`)

// cached is a call on what holds copies only.
var cached = regexp.MustCompile(`(?i)\b[\w.]*(?:cache|redis)[\w.]*\.deleteMany\(`)

// emptied gives the call in code that empties a table or overwrites a value in every row, or
// the SQL that does. in gives the text of a file of SQL that the code reads.
func emptied(code string, hash bool, in func(file string) []string) (string, loss) {
	code += spliced(code, hash)
	bare := cached.ReplaceAllString(quiet(code, hash, false), "")
	if call := emptiesTable.FindString(bare); call != "" {
		return strings.TrimRight(call, "( "), sqlRemoval
	}
	if call, does := sqlIn(code, hash, in); does != sqlNoLoss {
		return call, does
	}
	if call := fillsTable.FindString(bare); call != "" {
		return strings.TrimRight(call, "( "), sqlEveryRow
	}
	return "", sqlNoLoss
}

var (
	production = regexp.MustCompile(`(?i)(?:=["']?([\w./:@-]*)|\.env\.|settings[./]|(?:-e|--env|--environment)\s+["']?)prod(?:uction)?\b`)
	// What stands before it in nonprod, pre-production and reprod.
	notIt = regexp.MustCompile(`(?i)[a-z]$|(?:^|[^a-z])(?:non|not|no|pre)[-_]$`)
	// And one that points it at a database made for tests.
	atTests = regexp.MustCompile(`(?i)(?:_ENV=|--env[= ]|-e\s+)["']?(?:test|testing|dev|development|local|ci)\b`)
	// Options that make one of them only print what it would do.
	printsOnly   = []string{"--sql", "--pretend", "--dry-run", "--dump-sql", "--help", "-h"}
	startsOthers = regexp.MustCompile(`^(?:bundle|poetry|pipenv|uv|php|ruby|heroku|run|exec|python[\d.]*)$`)
	// An address the command hands a framework, in a variable of any name.
	databaseURL = regexp.MustCompile(`(?i)\b\w*(?:DATABASE|DB|POSTGRES|MYSQL|DIRECT)\w*=["']?([a-z][\w+.-]*://[^\s"']*)`)
	// The ones that have a database for each environment, in a file of the project.
	byEnvironment = regexp.MustCompile(`^(?:rails|rake|artisan|console|sequelize|sequelize-cli|knex|mix)$`)
)

// atProduction reports text of a command that points it at production: a setting
// (RAILS_ENV=production, --env=production), an environment file, or a settings module.
func atProduction(text string) bool {
	return slices.ContainsFunc(production.FindAllStringSubmatch(text, -1), func(found []string) bool {
		return !notIt.MatchString(found[1]) || atProduction("="+found[1])
	})
}

var (
	inVariable = regexp.MustCompile(`\$(?:\{[^}]*\}|\w+)`)
	portOf     = regexp.MustCompile(`:(?:\d|\$\{[^}]*\}|\$\w+)*$`)
)

// hostedURL reports the address of a database on another machine. A host that is all in a
// variable can be either. What follows sqlite:// is a file.
func hostedURL(text string) bool {
	return slices.ContainsFunc(databaseURL.FindAllStringSubmatch(text, -1), func(found []string) bool {
		scheme, host, _ := strings.Cut(found[1], "://")
		if strings.HasPrefix(strings.ToLower(scheme), "sqlite") {
			return false
		}
		if end := strings.IndexAny(host, "/?#"); end >= 0 {
			host = host[:end]
		}
		host = portOf.ReplaceAllString(host[strings.LastIndex(host, "@")+1:], "")
		if rest := inVariable.ReplaceAllString(host, ""); rest != host {
			return strings.Contains(rest, ".")
		}
		return !nearby(host)
	})
}

// framework refuses such a reset, and a console told to empty a table. written is the command
// as it is written, and env what the script has exported before it.
func (d *decider) framework(run running, written, env string, input shellInputData) {
	program, args := path.Base(run.name), d.spelled(run)
	if runners[program] {
		program, args = startedIn(program, args)
	}
	away, dyno := d.away, false
	for startsOthers.MatchString(program) {
		dyno = dyno || program == "heroku" && len(args) > 0 && args[0] == "run"
		away = away || dyno
		for len(args) > 0 && strings.HasPrefix(args[0], "-") {
			if _, rest, ok := valueOption(args, "-a", "--app", "-r", "--remote", "-s", "--size", "-e", "--env"); ok && away && !d.away {
				args = rest
				continue
			}
			args = args[1:]
		}
		if len(args) == 0 {
			return
		}
		if dyno { // heroku run "rails db:reset"
			said, code := args[0], []string(nil)
			if i := strings.IndexAny(said, `'"`); i >= 0 && strings.HasSuffix(said[i+1:], said[i:i+1]) { // "rails runner 'User.delete_all'"
				said, code = said[:i], []string{said[i+1 : len(said)-1]}
			}
			args = slices.Concat(strings.Fields(said), code, args[1:])
		}
		if len(args) == 0 {
			return
		}
		program, args = path.Base(args[0]), args[1:]
	}
	// What the command says itself goes before what was exported earlier. An environment for
	// tests has a database of its own, unless the address of another one is set, as it always
	// is on Heroku.
	hosted := hostedURL(written) || hostedURL(env) && !databaseURL.MatchString(written)
	live := atProduction(written) || program == "gitlab-rails" // which comes with a GitLab server only
	tests := (atTests.MatchString(written) || atTests.MatchString(env)) && !hosted && !dyno && (!away || byEnvironment.MatchString(program))
	from := ""
	if !live && !tests && !away && !hosted {
		is := d.frameworkEnv(run.cwd, program, strings.Join([]string{d.typed, written, env}, "\n"))
		hosted, from = is.far && !is.near, is.from
	}
	if !live && (tests || !away && !hosted && !atProduction(env)) {
		return
	}
	if slices.ContainsFunc(args, func(arg string) bool { return slices.Contains(printsOnly, arg) }) {
		return
	}
	where := "this command points it at production"
	switch {
	case program == "gitlab-rails":
		where = "that is the GitLab server's own database"
	case away:
		where = "it would run on another machine"
	case hosted && !live:
		where = "the address it is given is on another machine"
		if from != "" {
			where = "its database is on another machine (" + from + ")"
		}
	}
	if start := consoles[program]; start != "" && slices.ContainsFunc(args, func(arg string) bool { return slices.Contains(strings.Split(start, "|"), arg) }) {
		if call, does := emptied(strings.Join(args, " ")+"\n"+input.text(), program != "artisan", func(file string) []string { return d.sqlTexts(run.cwd, file) }); does != sqlNoLoss && !(slices.Contains(args, "--sandbox") || slices.Contains(args, "-s") && !slices.ContainsFunc(args, func(arg string) bool { return arg == "runner" || arg == "r" })) {
			d.takesAll(call, does, where)
			return
		}
	}
	for _, reset := range resets {
		if !slices.Contains(strings.Split(reset[0], "|"), program) {
			continue
		}
		var said []string
		for _, want := range reset[1:] {
			if i := slices.IndexFunc(args, func(arg string) bool { return slices.Contains(strings.Split(want, "|"), arg) }); i >= 0 {
				said = append(said, args[i])
			}
		}
		if len(said) != len(reset)-1 {
			continue
		}
		d.refuse(answer{Rule: ruleDatabase, Fixed: true}, refused,
			"`"+program+" "+strings.Join(said, " ")+"` empties a whole database, and "+where+".", askFirst)
		return
	}
}
