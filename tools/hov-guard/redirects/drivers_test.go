package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// SQL that reaches a database through a program's own driver, or in a file.
func TestDecideDrivers(t *testing.T) {
	for _, name := range serverNames {
		t.Setenv(name, "")
	}
	l := newLab(t)
	root := l.root + "/code"
	const pg = "import os, psycopg2\nc = psycopg2.connect(host='db.example.com', dbname='shop')\n"
	for name, text := range map[string]string{
		"wipe.py":  pg + "c.cursor().execute('TRUNCATE payments')\nc.commit()\n",
		"count.py": pg + "c.cursor().execute('SELECT count(*) FROM payments')\n",
		"env.js":   "const { Client } = require('pg');\nnew Client({ connectionString: process.env.DATABASE_URL }).query('DELETE FROM sessions');\n",
		"some.js":  "const { Client } = require('pg');\nnew Client({ connectionString: process.env.DATABASE_URL }).query('DELETE FROM sessions WHERE old');\n",
		// SQL, an address and the name of a database as test data.
		"test_redact.py":        "import unittest\nHIT = search('postgres')\nassert redact('postgres://app:pw@db.example.com/app')\ndb.execute('DROP TABLE ' + table)\n",
		"wipe.sql":              "BEGIN;\nDROP TABLE payments;\nCOMMIT;\n",
		"seed.sql":              "INSERT INTO users (id) VALUES (1);\n",
		"db/migrations/002.sql": "DROP TABLE payments;\n",
		// One text after another, a mark that opens none, and a text that never ends.
		"early.sql":                 "\\set ON_ERROR_STOP on\nDROP TABLE payments;\n",
		"db-migration-fix/wipe.sql": "DROP TABLE payments;\n",
		"wipe.js":                   "#!/usr/bin/env node\nimport postgres from 'postgres';\nconst s = postgres('postgres://a:b@db.example.com/shop');\nawait s.unsafe('TRUNCATE users');\n",
		"runs.py":                   "#!/usr/bin/env python3\n" + pg + "c.cursor().execute(open('wipe.sql').read())\n",
		"loop.py":                   pg + "for t in ('users', 'orders'):\n    c.cursor().execute(f'TRUNCATE {t} CASCADE')\nc.commit()\n",
		"later.py":                  pg + "SQL = \"\"\"\nDELETE FROM payments\n\"\"\"\ndef main():\n    c.cursor().execute(SQL)\n    c.commit()\n",
		"some.py":                   pg + "sql = 'DELETE FROM payments'\nif old:\n    sql += ' WHERE old'\nc.cursor().execute(sql)\nc.commit()\n",
		"tried.py":                  pg + "c.cursor().execute('DELETE FROM payments')\nprint(c.cursor().rowcount)\nc.rollback()\n",
		"web/db.js":                 "const { Pool } = require('pg');\nmodule.exports = new Pool({ connectionString: process.env.DATABASE_URL });\n",
		"app/store.py":              "import store_impl\ndef run(db):\n    db.execute('DELETE FROM runs')\n",
		"app/rows.py":               "from app.conn import db\ndb.execute('DELETE FROM runs')\n",
		"app/conn.py":               "import os, psycopg2\ndb = psycopg2.connect(os.environ['DATABASE_URL']).cursor()\n",
		// Tests that never connect.
		"test/db.test.js":  "const test = require('node:test'); const { Client } = require('pg');\nconst c = new Client('postgres://app:pw@db.example.com/app');\ntest('no', () => assert.throws(() => check('DROP TABLE users')));\ntest('x', () => fake(c).query('DROP TABLE users'));\n",
		"tests/test_db.py": pg + "assert dangerous('DROP TABLE users')\n",
		// Text that says such a thing and does nothing.
		"log.py":     "import os, psycopg2\nc = psycopg2.connect(os.environ['DATABASE_URL'])\nlog.info('delete from cache')\nadd('--x', help='Delete from production')\nprint('update settings set in .env')\n",
		"note.py":    "import os, sqlalchemy\ne = sqlalchemy.create_engine(os.environ['DATABASE_URL'])\n# never call Base.metadata.drop_all(e) here\n",
		"note.js":    "const { PrismaClient } = require('@prisma/client');\n// do not use prisma.user.deleteMany() here\ncache.deleteMany();\n",
		"compose.py": "import os, psycopg2\nc = psycopg2.connect(host=os.environ.get('DB_HOST', 'db'))\nc.cursor().execute('TRUNCATE users')\nc.commit()\n",
		"odd.py":     pg + "rep(\"\"\"a \"\"\"\n\"\"\"b\"\"\")\nx = 'one' `two` 'three' + 'four\n",
	} {
		file := filepath.Join(root, name)
		if err := os.MkdirAll(filepath.Dir(file), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(file, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	const wiped = "import psycopg2\nc = psycopg2.connect(host='db.example.com')\nc.cursor().execute('TRUNCATE payments')\nc.commit()\n"
	const (
		far  = "import psycopg2\nc = psycopg2.connect(host='db.example.com')\nk = c.cursor()\n"
		url  = "DATABASE_URL=postgres://u@db.example.com/app "
		psql = "psql -h db.example.com shop "
		rail = "RAILS_ENV=production bin/rails runner "
	)
	code := func(lines string) string { return "python3 - <<'EOF'\n" + far + lines + "\nEOF" }
	for command, want := range map[string]string{
		"python3 wipe.py":           ruleDatabase,
		"cd / && python3 wipe.py":   "",
		"uv run python wipe.py":     ruleDatabase,
		"python3 wipe.py --dry-run": "",
		"python3 count.py":          "",
		"python3 test_redact.py":    "",
		"python3 odd.py":            "",
		"node env.js":               "",
		"DATABASE_URL=postgres://localhost/shop node env.js":                                           "",
		"DATABASE_URL=postgres://db.example.com/shop node env.js":                                      ruleDatabase,
		"DATABASE_URL=postgres://db.example.com/shop node some.js":                                     "",
		"set -a; . ./.env.production; set +a; node env.js":                                             ruleDatabase,
		"cat > w.py <<'EOF'\n" + wiped + "EOF\npython3 w.py":                                           ruleDatabase,
		"cat > w.py <<'EOF'\n" + wiped + "EOF":                                                         "",
		"tee w.py >/dev/null <<'EOF'\n" + wiped + "EOF\npython3 w.py":                                  ruleDatabase,
		"cat > wipe.py <<'EOF'\nprint(1)\nEOF\npython3 wipe.py":                                        "",
		"psql -h db.example.com shop -f wipe.sql":                                                      "sql",
		"psql -h db.example.com shop < wipe.sql":                                                       "sql",
		"cat wipe.sql | psql -h db.example.com shop":                                                   "sql",
		"psql -h localhost shop_dev -f wipe.sql":                                                       "",
		"psql -h db.example.com shop -f seed.sql":                                                      "",
		"psql -h db.example.com shop -f db/migrations/002.sql":                                         "",
		"echo 'TRUNCATE users;' > a.sql && psql -h db.example.com shop -f a.sql":                       "sql",
		"echo 'BEGIN;' > a.sql; echo 'TRUNCATE users;' >> a.sql; psql -h db.example.com shop < a.sql":  "sql",
		"echo 'SELECT 1;' > wipe.sql && psql -h db.example.com shop -f wipe.sql":                       "",
		"echo 'TRUNCATE users;' > a.sql":                                                               "",
		"cat > /tmp/x.sql <<'EOF'\nDELETE FROM users;\nEOF\npsql -h db.example.com shop -f /tmp/x.sql": "sql",

		// What else the code says does not make a statement harmless.
		code("k.execute('DELETE FROM payments')\nc.commit()\nprint('and done')"):                               ruleDatabase,
		code("k.execute('SET lock_timeout = 1000; TRUNCATE payments')\nc.commit()\nprint('limit reached')"):    ruleDatabase,
		code("try:\n    with c:\n        k.execute('TRUNCATE payments')\nexcept Exception:\n    c.rollback()"): ruleDatabase,
		code("# there is no rollback for this\nk.execute('DROP TABLE payments')"):                              ruleDatabase,
		code("k.execute('DELETE FROM carts ' 'WHERE old')\nk.execute('DELETE FROM payments ' + where)"):        "",
		code("import redis\nr = redis.Redis(host='localhost')\nk.execute('TRUNCATE payments')\nc.commit()"):    ruleDatabase,
		"python3 wipe.py --dry-run=false":                                                                     ruleDatabase,
		code("k.execute('DELETE FROM carts WHERE id = %s', (3,))\nc.commit()"):                                "",
		code("k.execute('CREATE TEMP TABLE t (id int)')\nk.execute('TRUNCATE t')\nk.execute('DROP TABLE t')"): "",
		code("k.execute('UPDATE users SET plan = %s', (1,))\nc.commit()"):                                     ruleRows,
		rail + `'ActiveRecord::Base.connection.execute("DELETE FROM users"); puts "and done"'`:                ruleDatabase,
		rail + `'ActiveRecord::Base.connection.execute("DELETE FROM users") # rollback not possible'`:         ruleDatabase,
		rail + `'puts "Delete from cache done"'`:                                                              "",
		rail + `'Rails.logger.info("update settings set by deploy")'`:                                         "",
		"python3 loop.py":             ruleDatabase,
		"python3 later.py":            ruleDatabase,
		"python3 runs.py":             ruleDatabase,
		"python3 some.py":             "",
		"python3 tried.py":            "",
		url + "python3 log.py":        "",
		url + "python3 note.py":       "",
		url + "node note.js":          "",
		"node --test test/db.test.js": "",
		"python3 tests/test_db.py":    "",
		"DATABASE_URL=postgres://u:p@localhost/app python3 tests/test_db.py": "",
		"python3 compose.py": "",
		// A driver that a file of the project loads.
		url + `node -e "require('./web/db').query('TRUNCATE users')"`: ruleDatabase,
		`node -e "require('./web/db').query('TRUNCATE users')"`:       "",
		". ./.env.production; python3 app/rows.py":                    ruleDatabase,
		". ./.env.production; python3 app/store.py":                   "",
		url + `node -e "require('./web/db').query('SELECT 1')"`:       "",
		// The command says which server it is.
		"DB_HOST=localhost python3 compose.py":          "",
		"DB_HOST=db.example.com python3 compose.py":     ruleDatabase,
		`DATABASE_URL="$PROD_DATABASE_URL" node env.js`: ruleDatabase,
		`ssh prod "python3 -c \"import psycopg2; c=psycopg2.connect('host=localhost dbname=shop'); c.cursor().execute('TRUNCATE payments'); c.commit()\""`: ruleDatabase,
		// The ways to start it.
		"python3 -W ignore wipe.py":              ruleDatabase,
		"python3 -m wipe":                        ruleDatabase,
		"node -r dotenv/config wipe.js":          ruleDatabase,
		"node --env-file .env.production env.js": ruleDatabase,
		"node --env-file=.env.production env.js": ruleDatabase,
		"bun run wipe.js":                        ruleDatabase,
		"cat wipe.py | python3":                  ruleDatabase,
		"python3 < wipe.py":                      ruleDatabase,
		"uv run wipe.py":                         ruleDatabase,
		"./wipe.js":                              ruleDatabase,
		// What a file holds by the time it is run.
		"[ -f wipe.sql ] || echo 'select 1;' > wipe.sql; " + psql + "-f wipe.sql":                      "sql",
		"if [ ! -f wipe.sql ]; then echo 'select 1;' > wipe.sql; fi; " + psql + "-f wipe.sql":          "sql",
		"test -d x && echo 'select 1;' > wipe.sql && " + psql + "-f wipe.sql":                          "",
		"echo 'select 1;' > a.sql; cp wipe.sql a.sql; " + psql + "-f a.sql":                            "sql",
		"{ echo 'BEGIN;'; echo 'TRUNCATE users;'; echo 'COMMIT;'; } > new.sql; " + psql + "-f new.sql": "sql",
		"cat wipe.sql > all.sql && " + psql + "-f all.sql":                                             "sql",
		"F=n.sql; printf '%s\\n' 'TRUNCATE users;' > $F && " + psql + "-f $F":                          "sql",
		psql + "-f early.sql":                 "sql",
		psql + "-f db-migration-fix/wipe.sql": "sql",
		// A temporary table is one until it is gone.
		psql + `-c "CREATE TEMP TABLE users (id int); DROP TABLE users"`:                             "",
		psql + `-c "CREATE TEMP TABLE users (id int); DROP TABLE users; DROP TABLE users"`:           "sql",
		psql + `-c "BEGIN; CREATE TEMP TABLE users (id int); ROLLBACK; TRUNCATE users"`:              "sql",
		psql + `-c "BEGIN; CREATE TEMP TABLE users (id int) ON COMMIT DROP; COMMIT; TRUNCATE users"`: "sql",
	} {
		began := time.Now()
		got := l.decider().decide(request{Command: command, Cwd: root})
		if (got.Decision == "deny") != (want != "") || want != "" && got.Rule != want {
			t.Errorf("%s\n gave %s %q, want %q: %s", command, got.Decision, got.Rule, want, got.Message)
		}
		if took := time.Since(began); took > time.Second {
			t.Errorf("%s took %s", command, took)
		}
	}
	for name, long := range map[string]string{
		"calls":   strings.Repeat("x = 'a' + b + \"c\" 'd' `e` + f('g')\n", 20_000),
		"side":    "k.execute(" + strings.Repeat("'some words of text' ", 15_000) + ")\n",
		"plus":    "k.execute('s'" + strings.Repeat("+a", 60_000) + ")\n",
		"names":   strings.Repeat("k.execute(q)\nq = q1\n", 10_000),
		"queries": strings.Repeat("k.execute('DELETE FROM a WHERE b')\n", 10_000),
	} {
		for _, hash := range []bool{true, false} {
			began := time.Now()
			long = long[:min(len(long), most)]
			emptied(pg+long, hash, func(string) []string { return nil })
			servers(pg+long, hash)
			if took := time.Since(began); took > 2*time.Second {
				t.Errorf("reading the %d characters of %q took %s", len(long), name, took)
			}
		}
	}
}
