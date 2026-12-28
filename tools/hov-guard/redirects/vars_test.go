package main

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"os/exec"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// What a command puts in a variable is read as if it were written out, so a folder it
// removes is judged where no stand-in would.
func TestDecideOwnVariables(t *testing.T) {
	t.Setenv("TEST_READS", "read")
	l := newLab(t)
	for _, c := range []struct{ command, rule string }{
		// Known, and nothing to keep.
		{`B={root}/tmp/job; rm -rf "$B/old"`, ""},
		{`B={root}/tmp/job && rm -rf $B`, ""},
		{`B={root}/tmp/job; [ -d "$B" ] && [[ -n $B ]] && rm -rf "$B"`, ""},
		{`export B={root}/tmp/job; mkdir -p $B; rm -rf "${B}/old" "${B:?}/new"`, ""},
		{`A={root}/tmp; B=$A/job; (rm -rf "$B")`, ""},
		{`B={root}/tmp/job; if true; then rm -rf "$B"; fi; rm -rf "$B"`, ""},
		{`B={root}/tmp/job; for f in a b; do rm -rf "$B/$RANDOM"; done`, ruleUnchecked},
		{`B={root}/tmp/job; bash -c "rm -rf $B/x"`, ""},
		// Known, and kept.
		{`B=~/SITES/repo-a; rm -rf "$B"`, keep.Checkout},
		{`B=$HOME; rm -rf "$B"`, keep.Home},
		{`B={home}/SITES; C=repo-a; rm -rf $B/$C`, keep.Checkout},
		{`B={repo}; cd "$B" && rm -rf .git`, keep.History},
		{`B={repo}; ssh box "rm -rf $B/x"`, ""},
		{`D=/dev/fake0; mkfs.ext4 $D`, "disk"},
		{`D=/dev/fake0; cat x > $D`, "disk"},
		{`B={repo}; HOV_GUARD_REMOVE=$B rm -rf "$B"`, ""},
		{`B={repo}; export HOV_GUARD_REMOVE="$B"; rm -rf "$B"`, ""},
		{`B={repo}; HOV_GUARD_REMOVE=$B true; rm -rf "$B"`, ""},
		// Anything that may have changed it leaves it unknown.
		{`B={root}/tmp/job; B=$(pwd); rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; B+=/../..; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; read -r B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; builtin read B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; printf -v B /home; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; unset B; rm -rf "$B/home"`, ruleUnchecked},
		{`B={root}/tmp/job; for B in a b; do :; done; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; test -n "$X" && B=$X; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; if test -n "$X"; then B=~; fi; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; while rm -rf "$B"; do B=$X; done`, ruleUnchecked},
		{`B={root}/tmp/job; f() { B=$X; }; f; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; f() { rm -rf "$B"; }; B=$X; f`, ruleUnchecked},
		{`B={root}/tmp/job; eval "$X"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; . ./settings; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; f() { . ./settings; }; f; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; declare -n B=C; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; export "B=$HOME"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; declare "B=$HOME"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; v=B=$HOME; export $v; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; export $(cat settings); rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; n=B; printf -v "$n" %s "$HOME"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; n=B; printf -v$n %s "$HOME"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; f() { local -n o=$1; o=$HOME; }; f B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; for i in 1 2; do rm -rf "$B"; eval B=$HOME; done`, ruleUnchecked},
		{`B={root}/tmp/job; while read -r l; do rm -rf "$B"; . ./settings; done`, ruleUnchecked},
		{`B={root}/tmp/job; until rm -rf "$B"; do command eval "$X"; done`, ruleUnchecked},
		{`B={root}/tmp/job; r=read; $r B <<<"$HOME"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; $r B <<<"$HOME"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; e=eval; command "$e" "B=$HOME"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; PY=python3; "$PY" x.py; rm -rf "$B"`, ""},
		{`PY=$(command -v python3); B={root}/tmp/job; "$PY" x.py; rm -rf "$B"`, ""},
		{`PY="$(which python3)"; B={root}/tmp/job; $PY x.py; rm -rf "$B"`, ""},
		{`R=$(command -v read); B={root}/tmp/job; $R B; rm -rf "$B"`, ruleUnchecked},
		{`R=$(cat name); B={root}/tmp/job; $R B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; "$PYTHON_OF_NOBODY" x.py; rm -rf "$B"`, ""},
		{`B={root}/tmp/job; $PYTHON_OF_NOBODY read B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; read -r P; "$P" B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; P=ls; for P in read; do "$P" B; done; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; P=re; P+=ad; "$P" B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; : "${P:=read}"; "$P" B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; f() { P=python3; "$P" x.py; }; f; rm -rf "$B"`, ""},
		{`B={root}/tmp/job; "$TEST_READS" B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; "$1" B; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; "$@"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; PY=$HOME/bin/python3; $HOME/bin/x; "$PY" x.py; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; "$HOME/bin/x" y; rm -rf "$B"`, ""},
		{`B={root}/tmp/job; export "C=$HOME"; rm -rf "$B"`, ""},
		{`B={root}/tmp/job; printf -v n %s x; declare -r C=1; rm -rf "$B"`, ""},
		{`B={root}/tmp/job; printf '%s\n' "$B"; for i in 1 2; do rm -rf "$B"; done`, ""},
		{`B={root}/tmp/job; trap 'B=/home' DEBUG; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; : "$(( B = 1 ))"; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; : "${B:=x}"; rm -rf "$B"`, ruleUnchecked},
		{`rm -rf "$B"; B={root}/tmp/job`, ruleUnchecked},
		{`(B={root}/tmp/job); rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job true; rm -rf "$B"`, ruleUnchecked},
		{`B={root}/tmp/job; bash -c 'rm -rf "$B"'`, ruleUnchecked},
		{`B="{root}/tmp/job *"; rm -rf $B`, ruleUnchecked},
		{`B={root}/tmp/job; IFS=/; rm -rf $B`, ruleUnchecked},
		{`B={root}/tmp/job; rm -rf "${B%/*}"`, ruleUnchecked},
		{`B={root}/tmp/job; rm -rf "${!B}"`, ruleUnchecked},
		{`B={root}/tmp/job; rm -rf '$B'`, ""},
		// mktemp can fail, and then this is /home.
		{`T=$(mktemp -d); rm -rf "$T/home"`, ruleUnchecked},
	} {
		a := l.decider().decide(request{Command: l.fill(c.command), Cwd: l.root + "/tmp", NoStandIn: true})
		if a.Rule != c.rule || (a.Decision == "deny") != (c.rule != "") {
			t.Errorf("%s: got %s %q, want %q", c.command, a.Decision, a.Rule, c.rule)
		}
	}
}

// A pattern in the last part of a path is filled in like the shell does.
func TestDecidePatterns(t *testing.T) {
	l := newLab(t)
	for _, c := range []struct{ command, rule string }{
		{`rm -rf {root}/tmp/[0-9]*`, ""},
		{`rm -rf {root}/tmp/j*`, ""},
		{`cd {root}/tmp && rm -rf jo?`, ""},
		{`rm -rf {home}/SITES/repo-*`, keep.Checkout},
		{`rm -rf ~/SITES/repo-[a]`, keep.Checkout},
		{`rm -rf ~/SITE*`, keep.Checkouts},
		{`rm -rf ~/*/repo-a`, ruleUnchecked},
		{`rm -rf ~/SITES/[!x]*`, ruleUnchecked},
		{`rm -rf ~/SITES/{repo-a,b}`, ruleUnchecked},
		{`rm -rf "$X"/repo-*`, ruleUnchecked},
		{`rm -rf ~/SITES/.r*`, ""},
		{`rm -rf ~/SITES/repo-a/.g*`, keep.History},
		{`rm -rf ~/SITES/repo-a/.[!.]*`, keep.History},
	} {
		a := l.decider().decide(request{Command: l.fill(c.command), Cwd: l.root, NoStandIn: true})
		if a.Rule != c.rule || (a.Decision == "deny") != (c.rule != "") {
			t.Errorf("%s: got %s %q, want %q", c.command, a.Decision, a.Rule, c.rule)
		}
	}
}

// Writing a .env where there is none erases nothing.
func TestDecideNewSecretsFile(t *testing.T) {
	l := newLab(t)
	if err := os.WriteFile(filepath.Join(l.repo, ".env"), []byte("KEY=1"), 0o600); err != nil {
		t.Fatal(err)
	}
	const refusal = "protected_write"
	for _, c := range []struct{ command, rule string }{
		{`echo K=1 > {root}/tmp/job/.env`, ""},
		{`cd {root}/tmp/job && echo K=1 > .env`, ""},
		{`T=$(mktemp -d); cd "$T"; echo K=1 > .env; mkdir app; cd app; echo K=1 > ../.env; echo x > ../wt/.git/info/exclude`, ""},
		{`T="$(mktemp -d {root}/tmp/x.XXXX)" && cd "$T/app" && echo K=1 > .env`, ""},
		{`S={root}/tmp/new; mkdir -p $S/app; cd $S; echo K=1 > app/.env`, ""},
		{`T=$(mktemp -d); mkdir -p "$T/app"; cd "$T/app"; echo K=1 > .env`, ""},
		{`T=$(mktemp -d); git clone -q {repo} "$T/x" && cd "$T/x" && echo K=1 > .env`, ""},
		{`T=$(mktemp -d); cd "$T/x" || { echo no; exit 1; }; echo K=1 > .env`, ""},
		{`set -euo pipefail; T=$(mktemp -d); cd "$T/x"; echo K=1 > .env`, ""},
		{`T=$(mktemp -d); git clone -q {repo} "$T/x"; cd "$T/x"; echo K=1 > .env`, refusal},
		{`T=$(mktemp -d); cd "$T/app"; echo K=1 > .env`, refusal},
		{`T=$(mktemp -d); cd "$T/app" && ls; echo K=1 > .env`, refusal},
		{`T=$(mktemp -d); cd "$T/app" || echo no; echo K=1 > .env`, refusal},
		{`S={root}/tmp/new; false && mkdir -p $S; cd $S; echo K=1 > .env`, refusal},
		{`S={root}/tmp/new; if test -d x; then mkdir -p $S; fi; cd $S; echo K=1 > .env`, refusal},
		{`cd {repo}; echo K=1 > .env`, refusal},
		{`R={repo}; echo K=1 > "$R/.env"`, refusal},
		{`R={repo}; cd "$R" && echo K=1 > .env`, refusal},
		{`cd "$X"; echo K=1 > .env`, refusal},
		{`T=$(mktemp); cd "$T"; echo K=1 > .env`, refusal},
		{`T=$(mktemp -d); cd "$T"; cd ..; echo K=1 > .env`, refusal},
		{`T=$(mktemp -d); cd "$T"; echo K=1 > ../../.env`, refusal},
		{`T=$(mktemp -d); cd "$T"; cd "$X"; echo K=1 > .env`, refusal},
		{`T=$(mktemp -d); T=$X; cd "$T"; echo K=1 > .env`, refusal},
		{`S={root}/tmp/new; cd $S; echo K=1 > .env`, refusal},
		{`echo k > {root}/tmp/job/.ssh/authorized_keys`, refusal},
	} {
		a := l.decider().decide(request{Command: l.fill(c.command), Cwd: l.root})
		if a.Rule != c.rule || (a.Decision == "deny") != (c.rule != "") {
			t.Errorf("%s: got %s %q, want %q", c.command, a.Decision, a.Rule, c.rule)
		}
	}
}

// So with a file for SSH, but not one that it or Git acts on by its name alone.
func TestDecideNewFileInAKeyFolder(t *testing.T) {
	l := newLab(t)
	t.Setenv("HOME", l.home)
	for command, rule := range map[string]string{
		`echo "Host box" > ~/.ssh/box.conf`:                              "",
		`ssh-keyscan box > "$HOME/.ssh/hosts.d/box"`:                     "",
		`echo "Host box" > {home}/.ssh/box.conf`:                         "",
		`cd ~/.ssh && echo "Host box" > box.conf`:                        "",
		`echo x > ~/.ssh/id`:                                             "protected_write",
		`cd ~/.ssh && echo x > id`:                                       "protected_write",
		`echo x > ~/.ssh/config`:                                         "protected_write",
		`echo x > {home}/.ssh/authorized_keys`:                           "protected_write",
		`echo x > {repo}/.git/hooks/pre-push`:                            "protected_write",
		`HOME={root}/data; echo x > ~/.ssh/box.conf`:                     "protected_write",
		`echo "Host box" > ~/.ssh/box.conf; echo x > "$HOME/.ssh/id"`:    "protected_write",
		`ssh box 'echo x > ~/.ssh/id'; echo "Host box" > ~/.ssh/box.new`: "",
		`echo x > ~/away/../.ssh/box.conf`:                               "protected_write",
		`cp a.txt b.txt; echo A=1 > .env`:                                "",
		`mkdir -p link && echo A=1 > {root}/.env`:                        "",
		`ln -s id ~/.ssh/also; echo x > ~/.ssh/also`:                     "protected_write",
		`mv ~/.ssh/id ~/.ssh/was; echo x > ~/.ssh/was`:                   "protected_write",
	} {
		if a := newDecider().decide(request{Command: l.fill(command), Cwd: l.root}); a.Rule != rule {
			t.Errorf("%s: got %q, want %q", command, a.Rule, rule)
		}
	}
	for command, rule := range map[string]string{ // as the plugin asks
		`echo "Host box" > ~/.ssh/box.conf`:     "",
		`echo x > ~/.ssh/config`:                "protected_write",
		`echo x > "$HOME/.ssh/authorized_keys"`: "protected_write",
		`echo x > ~/.ssh/id`:                    "protected_write",
	} {
		d := newDecider()
		d.plugin = true
		if a := d.decide(request{Command: l.fill(command), Cwd: l.root}); a.Rule != rule {
			t.Errorf("plugin: %s: got %q, want %q", command, a.Rule, rule)
		}
	}
}

func TestDecideFrameworks(t *testing.T) {
	defer func(was func() bool) { contained = was }(contained)
	contained = func() bool { return true }
	newLab(t).check(t, []decideCase{
		{"a container beside this one", "", "DATABASE_URL=postgres://postgres:postgres@db:5432/app npx prisma migrate reset --force", "", "", ""},
		{"another server, from a container", "", "DATABASE_URL=postgres://db.example.com/app npx prisma migrate reset --force", ruleDatabase, "", "fixed"},
		{"a database beside this one", "", "dropdb -h db shop_test", "", "", ""},
		{"a server in a variable, from a container", "", `dropdb -h "$DB_HOST" shop_test`, ruleDatabase, "", "override"},
		{"a server in a variable set for it", "", `PGHOST=$DB_HOST dropdb shop_test`, ruleDatabase, "", "override"},
		{"a server by its number, from a container", "", "dropdb -h 2001:db8::1 shop_test", ruleDatabase, "", "override"},
	})
	contained = func() bool { return false }
	newLab(t).check(t, []decideCase{
		{"prisma on production", "", "DATABASE_URL=$PROD NODE_ENV=production npx prisma@6 migrate reset --force", ruleDatabase, "", "fixed"},
		{"an environment file", "", "set -a; . ./.env.production; set +a; pnpm prisma db push --accept-data-loss", ruleDatabase, "", "fixed"},
		{"django", "", "DJANGO_SETTINGS_MODULE=site.settings.production python manage.py flush --no-input", ruleDatabase, "", "fixed"},
		{"django by its own name", "", "./manage.py flush --settings=site.settings.prod", ruleDatabase, "", "fixed"},
		{"rails", "", "RAILS_ENV=production bundle exec rails db:drop db:create", ruleDatabase, "", "fixed"},
		{"laravel", "", "php artisan migrate:fresh --force --env=production", ruleDatabase, "", "fixed"},
		{"over ssh", "", "ssh web 'cd /srv/app && alembic downgrade base'", ruleDatabase, "", "fixed"},
		{"a script on another machine", "", "ssh web 'cd /srv/app && npx prisma migrate reset --force'", ruleDatabase, "", "fixed"},

		{"a development database", "", "npx prisma migrate reset --force", "", "", ""},
		{"here, at a port in a variable", "", "DATABASE_URL=postgres://u:p@127.0.0.1:$PORT/shop rails db:reset", "", "", ""},
		{"here, at a port that has a default", "", "DATABASE_URL=postgres://u:p@127.0.0.1:${PGPORT:-5432}/shop npx prisma migrate reset -f", "", "", ""},
		{"another server, at a port in a variable", "", "DATABASE_URL=postgres://u:p@db.example.com:$PORT/shop rails db:reset", ruleDatabase, "", "fixed"},
		{"a file in the project", "", "DATABASE_URL=sqlite://db/dev.sqlite3 rails db:reset", "", "", ""},
		{"rails here", "", "bin/rails db:drop db:create db:schema:load", "", "", ""},
		{"rails for tests, over ssh", "", "ssh ci 'cd app && RAILS_ENV=test bin/rails db:schema:load'", "", "", ""},
		{"a deploy", "", "NODE_ENV=production npx prisma migrate deploy", "", "", ""},
		{"a push that loses nothing", "", "NODE_ENV=production npx prisma db push", "", "", ""},
		{"only printed", "", "ssh web 'cd /srv/app && alembic downgrade head:base --sql'", "", "", ""},
		{"one step back", "", "ssh web 'cd /srv/app && alembic downgrade -1'", "", "", ""},
		{"a test word of another command", "", "ssh web 'cd /srv/app && grep -c . -e test log; bin/rails db:drop'", ruleDatabase, "", "fixed"},
		{"exported before", "", "export RAILS_ENV=production; bin/rails db:drop", ruleDatabase, "", "fixed"},
		{"set, then exported", "", "RAILS_ENV=production; export RAILS_ENV; bin/rails db:drop", ruleDatabase, "", "fixed"},
		{"for a shell", "", "RAILS_ENV=production sh -c 'bin/rails db:drop'", ruleDatabase, "", "fixed"},
		{"exported for tests, asked for production", "", "export RAILS_ENV=test; RAILS_ENV=production bin/rails db:drop", ruleDatabase, "", "fixed"},
		{"on Heroku", "", "heroku run -a shop rails db:drop", ruleDatabase, "", "fixed"},
		{"a production word of another command", "", "docker build --target=prod . && bin/rails db:reset", "", "", ""},
		{"another branch", "", "git log --grep=prod -3; npx prisma migrate reset --force", "", "", ""},
		{"exported for tests, on another machine", "", "ssh ci 'export RAILS_ENV=test; bin/rails db:drop'", "", "", ""},
		{"not production", "", "DATABASE_URL=postgres://localhost/nonprod bin/rails db:drop", "", "", ""},
		{"before production", "", "DATABASE_URL=postgres://localhost/myapp_pre-prod APP_ENV=non-production bin/rails db:reset", "", "", ""},
		{"production, by its address", "", "DATABASE_URL=postgres://localhost/shop_prod bin/rails db:drop", ruleDatabase, "", "fixed"},
		{"production's server", "", "DATABASE_URL=postgres://prod.example.com/shop_nonprod bin/rails db:drop", ruleDatabase, "", "fixed"},
		{"tests on Heroku", "", "heroku run rails db:drop RAILS_ENV=test -a shop", ruleDatabase, "", "fixed"},
		{"tests that choose no database", "", "ssh web 'cd /srv/app && NODE_ENV=test npx prisma migrate reset --force'", ruleDatabase, "", "fixed"},
		{"another server", "", "DATABASE_URL=postgres://db.example.com/app npx prisma migrate reset --force", ruleDatabase, "", "fixed"},
		{"another server, exported", "", "export DATABASE_URL='postgresql://me:x@db.example.com:5432/app'; RAILS_ENV=test bin/rails db:reset", ruleDatabase, "", "fixed"},
		{"another server before, this one now", "", "export DATABASE_URL=postgres://db.example.com/app; DATABASE_URL=postgres://localhost/app npx prisma migrate reset", "", "", ""},
		{"a machine by its short name", "", "DATABASE_URL=postgres://postgres:postgres@db:5432/app npx prisma migrate reset --force", ruleDatabase, "", "fixed"},
		{"a name that only begins like it", "", "DATABASE_URL=postgres://host.docker.example.com/app npx prisma migrate reset --force", ruleDatabase, "", "fixed"},
		{"this machine, from a container", "", "DATABASE_URL=postgres://host.docker.internal/app npx prisma migrate reset --force", "", "", ""},
		{"a server with a part in a variable", "", "DATABASE_URL=postgres://$REGION.example.com/app npx prisma migrate reset --force", ruleDatabase, "", "fixed"},
		{"another server, from a container that runs", "", "docker compose exec -e DATABASE_URL=postgres://db.example.com/app web npx prisma migrate reset --force", ruleDatabase, "", "fixed"},
		{"production, in a container that runs", "", "docker exec -e RAILS_ENV=production web bin/rails db:drop", ruleDatabase, "", "fixed"},
		{"a container on another machine", "", "ssh web docker exec shop bin/rails db:drop", ruleDatabase, "", "fixed"},
		{"beside a container that runs", "", "docker compose exec -e DATABASE_URL=postgres://db/app web npx prisma migrate reset --force", "", "", ""},
		{"in a container that runs", "", "docker compose exec web bin/rails db:reset", "", "", ""},
		{"a password in a variable, here", "", `DATABASE_URL="postgres://me:$PW@localhost/app" npx prisma migrate reset --force`, "", "", ""},
		{"text about it", "", `NODE_ENV=production; git commit -m "stop prisma migrate reset"`, "", "", ""},
	})
}

func TestDecideThrowawayDatabases(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"made for tests", "", "dropdb shop_test", "", "", ""},
		{"numbered", "", "dropdb --if-exists ci_4021 test-7", "", "", ""},
		{"one of the two", "", "dropdb shop_test shop", ruleDatabase, "", "override"},
		{"a word that only holds it", "", "dropdb contest", ruleDatabase, "", "override"},
		{"the latest", "", "dropdb latest", ruleDatabase, "", "override"},
		{"a name in a variable", "", `dropdb "$DB"`, ruleDatabase, "", "override"},
		{"in SQL", "", "psql -c 'DROP DATABASE IF EXISTS shop_test'", "", "", ""},
		{"production in its name", "", "dropdb shop_prod_test", ruleDatabase, "", "override"},
		{"a backup", "", "dropdb temp_backup_prod", ruleDatabase, "", "override"},
		{"results of A/B tests", "", "dropdb ab_test", ruleDatabase, "", "override"},
		{"on another server", "", "dropdb -h db.example.com shop_test", ruleDatabase, "", "override"},
		{"on this one", "", "dropdb -h localhost -U me shop_test", "", "", ""},
		{"in SQL, production", "", "psql -c 'DROP DATABASE ci_prod'", "sql", "", "fixed"},
		{"in SQL, on another server", "", "psql -h db.example.com -c 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"in SQL, by an address", "", "psql postgres://me@db.example.com/postgres -c 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"in SQL, on this one", "", "psql postgres://me@localhost/postgres -c 'DROP DATABASE shop_test'", "", "", ""},
		{"on another server, in front", "", "PGHOST=db.example.com dropdb shop_test", ruleDatabase, "", "override"},
		{"on another server, exported", "", "export PGHOST=db.example.com; dropdb shop_test", ruleDatabase, "", "override"},
		{"on another server, for a shell", "", "PGHOST=db.example.com sh -c 'dropdb shop_test'", ruleDatabase, "", "override"},
		{"on a server in a variable", "", `PGHOST="$H" dropdb shop_test`, ruleDatabase, "", "override"},
		{"by an address", "", "PGHOSTADDR=192.0.2.7 dropdb -h localhost shop_test", ruleDatabase, "", "override"},
		{"by a service", "", "PGSERVICE=shop dropdb shop_test", ruleDatabase, "", "override"},
		{"by another database's address", "", "dropdb --maintenance-db=postgresql://db.example.com/postgres shop_test", ruleDatabase, "", "override"},
		{"by another database's name", "", "dropdb --maintenance-db postgres -ef shop_test", "", "", ""},
		{"options in one word", "", "dropdb -ehdb.example.com shop_test", ruleDatabase, "", "override"},
		{"an option cut short", "", "dropdb --hos=db.example.com shop_test", ruleDatabase, "", "override"},
		{"on this server, in front", "", "PGHOST=localhost PGUSER=me dropdb shop_test", "", "", ""},
		{"on this server after all", "", "export PGHOST=db.example.com; PGHOST=127.0.0.1 dropdb shop_test", "", "", ""},
		{"this server is said", "", "PGHOST=db.example.com dropdb -h localhost shop_test", "", "", ""},
		{"there", "", "ssh web 'dropdb shop_test'", ruleDatabase, "", "override"},
		{"in SQL, there", "", `ssh web "psql -c 'DROP DATABASE shop_test'"`, "sql", "", "fixed"},
		{"in SQL, -d and an address", "", "psql -d postgresql://db.example.com/postgres -c 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"in SQL, a host in the address", "", "psql 'postgresql:///postgres?host=db.example.com' -c 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"in SQL, one of two hosts", "", "psql postgresql://localhost,db.example.com/postgres -c 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"in SQL, words for an address", "", "psql -d 'host=db.example.com dbname=postgres' -c 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"in SQL, a service", "", "psql service=shop -c 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"in SQL, an address in a variable", "", `psql "$DATABASE_URL" -c 'DROP DATABASE shop_test'`, "sql", "", "fixed"},
		{"in SQL, in front", "", "PGHOST=db.example.com psql -c 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"in SQL, a new connection", "", `psql -c '\c "host=db.example.com"' -c 'DROP DATABASE shop_test'`, "sql", "", "fixed"},
		{"in SQL, another database here", "", `psql shop_test -c '\c postgres' -c 'DROP DATABASE shop_test'`, "", "", ""},
		{"in SQL, words for this one", "", "psql -d 'host=localhost dbname=postgres' -c 'DROP DATABASE shop_test'", "", "", ""},
		{"MySQL, in front", "", "MYSQL_HOST=db.example.com mysql -e 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"a password in a variable", "", `mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -e "DROP DATABASE IF EXISTS shop_test"`, "", "", ""},
		{"a user in a variable", "", `dropdb -U"$U" --port="$P" shop_test`, "", "", ""},
		{"a server in a variable", "", `mysql -h"$H" -e "DROP DATABASE shop_test"`, "sql", "", "fixed"},
		{"a word in a variable", "", `mysql "$X" -e "DROP DATABASE shop_test"`, "sql", "", "fixed"},
		{"MySQL, a file of options", "", "mysql --defaults-extra-file=/tmp/p.cnf -e 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"MySQL, a saved login", "", "mysql --login-path=shop -e 'DROP DATABASE shop_test'", "sql", "", "fixed"},
		{"MySQL, on this one", "", "mysql --defaults-extra-file=/tmp/p.cnf -h 127.0.0.1 -e 'DROP DATABASE shop_test'", "", "", ""},
		{"in a container", "", "docker exec db psql -U me -c 'DROP DATABASE shop_test'", "", "", ""},
		{"in a container, by its own tool", "", "docker exec -it db dropdb -U me shop_test", "", "", ""},
		{"in a container beside it", "", "docker compose exec web dropdb -h db shop_test", "", "", ""},
		{"in a container, the real one", "", "docker exec db dropdb -U me shop", ruleDatabase, "", "override"},
		{"in a container, the real one, by its name", "", "HOV_GUARD_REMOVE=shop docker exec db dropdb -U me shop", "", "", ""},
		{"in a pod", "", "kubectl exec db-0 --context=prod -n shop -- dropdb -U me shop", ruleDatabase, "", "override"},
		{"in a pod, by its name", "", "HOV_GUARD_REMOVE=shop kubectl exec db-0 --context=prod -- dropdb -U me shop", "", "", ""},
		{"in a pod on this machine, for tests", "", "kubectl exec --context kind-dev db-0 -- dropdb shop_test", "", "", ""},
		{"in a pod, listing", "", "kubectl exec db-0 --context=prod -- psql -l", "", "", ""},
		{"in a pod, a reset", "", "kubectl exec web-0 --context=prod -- bin/rails db:drop", ruleDatabase, "", "fixed"},
		{"in a pod, a migration", "", "kubectl exec web-0 --context=prod -- bin/rails db:migrate", "", "", ""},
		{"in a pod, then something here", "", "kubectl exec web-0 --context=prod -- ls && dropdb shop_test", "", "", ""},
		{"in a container, on another server", "", "docker compose exec web dropdb -h db.example.com shop_test", ruleDatabase, "", "override"},
		{"in a container, text", "", "docker exec web echo dropdb shop", "", "", ""},
		{"in SQL, the real one", "", "psql -c 'DROP DATABASE shop'", "sql", "", "fixed"},

		{"undone", "", "psql -c 'BEGIN; DELETE FROM orders; ROLLBACK;'", "", "", ""},
		{"undone, a table", "", "sqlite3 shop.db 'BEGIN; DROP TABLE orders; ROLLBACK'", "", "", ""},
		{"undone, then done", "", "psql -c 'BEGIN; DELETE FROM a; ROLLBACK; DELETE FROM a;'", "sql", "", "fixed"},
		{"kept", "", "psql -c 'BEGIN; DELETE FROM orders; COMMIT;'", "sql", "", "fixed"},
		{"kept, with an undo after it", "", "psql -c 'BEGIN; DELETE FROM a; COMMIT; BEGIN; SELECT 1; ROLLBACK;'", "sql", "", "fixed"},
		{"left open", "", "psql -c 'BEGIN; DELETE FROM orders;'", "sql", "", "fixed"},
		{"undone to a point", "", "psql -c 'BEGIN; DELETE FROM a; SAVEPOINT s; ROLLBACK TO s; COMMIT;'", "sql", "", "fixed"},
		{"before it", "", "psql -c 'DELETE FROM a; BEGIN; ROLLBACK;'", "sql", "", "fixed"},
		{"MySQL keeps a drop", "", "mysql -e 'BEGIN; DROP TABLE a; ROLLBACK;'", "sql", "", "fixed"},
		{"MySQL undoes a delete", "", "mysql -e 'START TRANSACTION; DELETE FROM a; ROLLBACK;'", "", "", ""},
		{"aborted", "", "psql -c 'BEGIN; DELETE FROM a; ABORT;'", "", "", ""},
		{"a kind of transaction", "", "psql -c 'BEGIN ISOLATION LEVEL SERIALIZABLE, READ WRITE; DELETE FROM a; ROLLBACK'", "", "", ""},
		{"started", "", "psql -c 'START TRANSACTION READ WRITE; DELETE FROM a; ROLLBACK AND NO CHAIN'", "", "", ""},
		{"deferred", "", "sqlite3 shop.db 'BEGIN DEFERRED; DELETE FROM a; ROLLBACK'", "", "", ""},
		{"undone, and another one begun", "", "psql -c 'BEGIN; DELETE FROM a; ROLLBACK AND CHAIN; DELETE FROM a; COMMIT'", "sql", "", "fixed"},
		{"in several texts", "", "psql -c BEGIN -c 'DELETE FROM a' -c ROLLBACK", "", "", ""},
		{"in several texts, kept", "", "psql -c BEGIN -c 'DELETE FROM a' -c COMMIT", "sql", "", "fixed"},
		{"in several texts, one unread", "", `psql -c BEGIN -c 'SELECT $$' -c 'DELETE FROM a' -c ROLLBACK`, "sql", "", "fixed"},
		{"in several texts, elsewhere in between", "", `psql -c BEGIN -c '\connect prod' -c 'DROP TABLE users' -c ROLLBACK`, "sql", "", "fixed"},
		{"after a command of psql", "", `psql -c '\timing on' -c 'DROP TABLE a'`, "sql", "", "fixed"},
		{"MySQL commits at a CREATE", "", "mysql -e 'BEGIN; DELETE FROM a; CREATE TABLE b (c int); ROLLBACK;'", "sql", "", "fixed"},
		{"MySQL commits at autocommit", "", "mysql -e 'BEGIN; DELETE FROM a; SET autocommit = 1; ROLLBACK;'", "sql", "", "fixed"},
		{"a procedure may commit", "", "mysql -e 'BEGIN; DELETE FROM a; CALL tidy(); ROLLBACK;'", "sql", "", "fixed"},
		{"MySQL reads in between", "", "mysql -e 'BEGIN; DELETE FROM a; SELECT count(*) FROM a; ROLLBACK;'", "", "", ""},
		{"a scratch file", "", "sqlite3 {root}/tmp/x.db 'drop table if exists t'", "", "", ""},
		{"a scratch file by its folder", "{root}/tmp", "sqlite3 x.db 'DELETE FROM t'", "", "", ""},
		{"a scratch file, and another", "", "sqlite3 {root}/tmp/x.db \"ATTACH 'shop.db' AS s; DELETE FROM s.t\"", "sql", "", "fixed"},
		{"a file of the project", "", "sqlite3 {repo}/shop.db 'DELETE FROM t'", "sql", "", "fixed"},
		{"every row, undone", "", "psql -c 'BEGIN; UPDATE a SET b = 1; ROLLBACK;'", "", "", ""},
	})
}

func TestDecideDataDeeperOverSSH(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"uploads", "", "ssh box 'rm -rf /srv/app/shared/uploads'", keep.Outside, "/srv/app/shared/uploads", "override"},
		{"a data folder in opt", "", "ssh box 'sudo rm -rf /opt/shop/data'", keep.Outside, "/opt/shop/data", "override"},
		{"data at the top of var", "", "ssh box 'rm -rf /var/data'", keep.Outside, "/var/data", "override"},
		{"backups", "", "ssh box 'sudo rm -rf /var/backups/*'", keep.Outside, "/var/backups", "override"},
		{"a packaged service's data", "", "ssh box 'rm -rf /var/opt/gitlab'", keep.Outside, "/var/opt/gitlab", "override"},
		{"a database's folder by its name", "", "ssh box 'rm -rf /opt/chat/app/postgres-data/*'", keep.Outside, "/opt/chat/app/postgres-data", "override"},
		{"logs, a cache and a program", "", "ssh box 'rm -rf /var/log/app /var/cache/app /opt/tool /opt/app/metadata'", "", "", ""},
		{"an old release", "", "ssh box 'rm -rf /srv/app/releases/2026-01-02'", "", "", ""},
		{"a build", "", "ssh box 'rm -rf /srv/app/dist/data'", "", "", ""},
		{"a report", "", "ssh box 'rm -rf /home/u/app/coverage/data'", "", "", ""},
		{"a release's own", "", "ssh box 'rm -rf /srv/app/releases/12/data'", "", "", ""},
		{"a cluster", "", "ssh box 'rm -rf /var/lib/postgresql/17'", keep.Outside, "/var/lib/postgresql/17", "override"},
		{"a pattern", "", "ssh box 'rm -rf /var/lib/mysql*'", keep.Outside, "/var/lib/mysql*", "override"},
		{"a pattern for clusters", "", "ssh box 'rm -rf /var/lib/postgresql/1[0-9]'", keep.Outside, "/var/lib/postgresql/1[0-9]", "override"},
		{"a pattern for all sites", "", "ssh box 'rm -rf /var/www*'", keep.Outside, "/var/www*", "override"},
		{"a pattern for a disk", "", "ssh box 'rm -rf /mnt/vol*'", keep.Outside, "/mnt/vol*", "override"},
		{"a pattern that fits data", "", "ssh box 'rm -rf /opt/shop/dat*'", keep.Outside, "/opt/shop/dat*", "override"},
		{"a pattern that fits /etc", "", "ssh box 'rm -rf /et*'", keep.System, "/et*", "fixed"},
		{"a pattern for old releases", "", "ssh box 'rm -rf /srv/app/releases/2025-*'", "", "", ""},
		{"a pattern for log files", "", "ssh box 'rm -rf ~/*.log'", "", "", ""},
		{"a pattern for a project", "", "ssh box 'rm -rf ~/proj*'", keep.Outside, "~/proj*", "override"},
		{"a pattern for logs", "", "ssh box 'rm -rf /srv/app/log-*'", "", "", ""},
	})
}

// A Git folder that git init made and nothing was saved in has nothing to lose.
func TestDecideUnusedGitFolder(t *testing.T) {
	l := newLab(t)
	fresh := l.home + "/SITES/fresh"
	if err := os.MkdirAll(fresh, 0o755); err != nil {
		t.Fatal(err)
	}
	git := func(args ...string) {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-C", os.Native(fresh)}, args...)...)
		cmd.Env = append(os.Environ(), "HOME=/nonexistent", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null")
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}
	git("init", "-q", "-b", "main")
	remove := []decideCase{{"unused", "{home}/SITES/fresh", "rm -rf .git", "", "", ""}}
	l.check(t, remove)
	if err := os.WriteFile(fresh+"/a.txt", []byte("work"), 0o644); err != nil {
		t.Fatal(err)
	}
	git("add", "a.txt")
	remove[0] = decideCase{"with a file staged", "{home}/SITES/fresh", "rm -rf .git", keep.History, "{home}/SITES/fresh/.git", ""}
	l.check(t, remove)
}
