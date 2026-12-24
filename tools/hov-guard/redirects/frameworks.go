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
	{"rails|rake", "db:drop|db:drop:all|db:reset|db:purge|db:setup|db:schema:load|db:structure:load|db:migrate:reset|db:truncate_all|db:seed:replant"},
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

// framework refuses such a reset. written is the command as it is written, and env what the
// script has exported before it.
func (d *decider) framework(run running, written, env string) {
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
		program, args = path.Base(args[0]), args[1:]
	}
	// What the command says itself goes before what was exported earlier. An environment for
	// tests has a database of its own, unless the address of another one is set, as it always
	// is on Heroku.
	hosted := hostedURL(written) || hostedURL(env) && !databaseURL.MatchString(written)
	live := atProduction(written)
	tests := (atTests.MatchString(written) || atTests.MatchString(env)) && !hosted && !dyno && (!away || byEnvironment.MatchString(program))
	if !live && (tests || !away && !hosted && !atProduction(env)) {
		return
	}
	if slices.ContainsFunc(args, func(arg string) bool { return slices.Contains(printsOnly, arg) }) {
		return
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
		where := "this command points it at production"
		switch {
		case away:
			where = "it would run on another machine"
		case hosted && !live:
			where = "the address it is given is on another machine"
		}
		d.refuse(answer{Rule: ruleDatabase, Fixed: true}, refused,
			"`"+program+" "+strings.Join(said, " ")+"` empties a whole database, and "+where+".", askFirst)
		return
	}
}
