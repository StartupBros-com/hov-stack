package main

import (
	"strings"
	"testing"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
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
		"rows.sql": "\\copy notes from stdin\r\n1\r\n\\.\r\nDROP TABLE users;\r\n",
		"dump.sql": "--\n-- PostgreSQL database dump\n--\n\n\\restrict mvW5JMDF83QVCq4\n\nSET lock_timeout = 0;\nDROP TABLE IF EXISTS public.users;\n",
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
		"fetched.py":                "import asyncpg\nasync def main():\n    c = await asyncpg.connect('postgres://a@db.example.com/shop')\n    await c.fetch('DELETE FROM users RETURNING id')\n",
		"reads.js":                  "const fs = require('fs'); const { Client } = require('pg');\nconst c = new Client('postgres://a@db.example.com/shop');\nc.query(fs.readFileSync('wipe.sql', 'utf8'));\n",
		"wipe.php":                  "<?php\n$db = new PDO('pgsql:host=db.example.com;dbname=shop');\n$db->exec('TRUNCATE users');\n",
		"cached.js":                 "const { Pool } = require('pg');\nthis.redis.cache.deleteMany();\n",
		"big.sql":                   strings.Repeat("INSERT INTO users (id) VALUES (1);\n", 6_000),
		"long.sql":                  "DROP TABLE users;\n" + strings.Repeat("INSERT INTO users (id) VALUES (1);\n", 20_000),
		"migrations/0007_drop.py":   "import os, psycopg2\nc = psycopg2.connect(os.environ['DATABASE_URL'])\nc.cursor().execute('ALTER TABLE users DROP COLUMN plan')\n",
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
		// Code in a text, and Ruby's own ways to write one.
		rail + `'puts "Deleted #{User.delete_all} users"'`:                                                                                     ruleDatabase,
		rail + `'s = name.gsub(/"/, ""); User.delete_all'`:                                                                                     ruleDatabase,
		rail + `'x = ?"; User.delete_all'`:                                                                                                     ruleDatabase,
		rail + `'DB << "DROP TABLE users"'`:                                                                                                    ruleDatabase,
		rail + `'c = ActiveRecord::Base.connection; c.send(:execute, "DROP TABLE users")'`:                                                     ruleDatabase,
		rail + `'puts "a / b"; x = User.count / 2; puts "User.delete_all is off"'`:                                                             "",
		"python manage.py shell -c 'print(f\"gone {User.objects.all().delete()}\")' --settings=shop.settings.production":                       ruleDatabase,
		code("print(f\"gone {k.execute('DELETE FROM users')}\")\nc.commit()"):                                                                  ruleDatabase,
		code("try:\n    k.execute('BEGIN')\n    k.execute('DELETE FROM users')\n    c.commit()\nexcept Exception:\n    k.execute('ROLLBACK')"): ruleDatabase,
		code("k.execute('BEGIN')\nk.execute('DELETE FROM users')\nk.execute('ROLLBACK')"):                                                      "",
		code("k.execute(open('wipe.sql', encoding='utf-8').read())"):                                                                           ruleDatabase,
		code("k.execute(open('seed.sql', 'r').read())"):                                                                                        "",
		"python3 fetched.py": ruleDatabase,
		"node reads.js":      ruleDatabase,
		// Code that holds such code as text.
		url + "python3 - <<'EOF'\nT = '''\nimport psycopg2\nputs \"#{User.delete_all}\"\nUser.delete_all\n'''\nopen('x.rb', 'w').write(T)\nEOF": "",
		"P='psql -h /tmp/pg -p 5439 -U postgres'; $P -f supabase/migrations/001.sql":                                                            "",
		"P='psql -h db.example.com -U postgres'; $P -f supabase/migrations/001.sql":                                                             ruleDatabase,
		"psql -h /tmp/pg -f supabase/migrations/001.sql":                                                                                        "",
		`A="aws ec2 --profile ops --region us-east-1"; $A delete-snapshot --snapshot-id snap-1`:                                                 "infrastructure",
		rail + `'flag = x ?"--all" : ""; User.delete_all'`:                                                                                      ruleDatabase,
		rail + "'x = name[/\"/]; User.delete_all'":                                                                                              ruleDatabase,
		rail + `'puts "n=#{User.all.each { |u| u.destroy }.size}"'`:                                                                             ruleDatabase,
		rail + `'puts %(gone #{User.delete_all})'`:                                                                                              ruleDatabase,
		"python manage.py shell -c 'print(fr\"{User.objects.all().delete()}\")' --settings=shop.settings.production":                            ruleDatabase,
		// Only looked at.
		"node --check wipe.js":                  "",
		"node -c wipe.js":                       "",
		"python3 wipe.py --help":                "",
		"php -l wipe.php":                       "",
		"php wipe.php":                          ruleDatabase,
		"python3 -I wipe.py":                    ruleDatabase,
		"python3 -d wipe.py":                    ruleDatabase,
		url + "python3 migrations/0007_drop.py": "",
		url + "node cached.js":                  "",
		"grep -v '^DROP' wipe.sql | " + psql:    "",
		"sed '/^DROP/d' wipe.sql | " + psql:     "",
		"cat big.sql big.sql big.sql > all.sql; " + psql + "-f wipe.sql": "sql",
		psql + "-f long.sql": "sql",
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
		psql + "-f early.sql":                                     "sql",
		psql + "-f rows.sql":                                      "sql",
		psql + "-f dump.sql":                                      "sql",
		psql + "-f db-migration-fix/wipe.sql":                     "sql",
		psql + `-c "DELETE FROM users RETURNING id"`:              "sql",
		psql + `-c "DELETE FROM users WHERE id = 1 RETURNING id"`: "",
		"psql -h db.example.com shop <<'EOF'\n\\copy (SELECT id FROM users) TO '/tmp/u.csv' CSV HEADER\nBEGIN;\nTRUNCATE users CASCADE;\n\\copy users(id) FROM '/tmp/u.csv' CSV HEADER\nCOMMIT;\nEOF": "sql",
		"psql -h db.example.com shop <<'EOF'\n\\copy users FROM '/tmp/u.csv'\nDROP TABLE old_users;\nEOF":                                                                                             "sql",
		"psql -h db.example.com shop <<'EOF'\n\\copy users FROM '/tmp/u.csv'\nSELECT count(*) FROM users;\nEOF":                                                                                       "",
		"psql -h db.example.com shop <<'EOF'\n\\COPY users TO '/tmp/u.csv'\nEOF":                                                                                                                      "",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes FROM stdin\nDROP TABLE users;\n\\.\nSELECT 1;\nEOF":                                                                                        "",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes FROM stdin\nDROP TABLE users;\nEOF":                                                                                                        "",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes FROM stdin\na\tb\n\\.\nDROP TABLE users;\nEOF":                                                                                             "sql",
		"psql -h db.example.com shop <<'EOF'\n\\copy (select * from notes where text = 'read from stdin') to '/tmp/n'\nDROP TABLE users;\nEOF":                                                        "sql",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes to '/tmp/rows from stdin'\nDROP TABLE users;\nEOF":                                                                                         "sql",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes(a)from stdin\nDROP TABLE users;\n\\.\nEOF":                                                                                                 "",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes to '/tmp/n'; DROP TABLE users;\nEOF":                                                                                                       "sql",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes to '/tmp/a;b';\nSELECT 1;\nEOF":                                                                                                            "",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes to '/tmp/n'; -- export\nDROP TABLE users;\nEOF":                                                                                            "sql",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes to '/tmp/n' -- export; nightly\nDROP TABLE users;\nEOF":                                                                                    "sql",
		"psql -h db.example.com shop <<'EOF'\n\\copy notes from stdin.csv\nDROP TABLE users;\nEOF":                                                                                                    "sql",
		"psql -h db.example.com shop <<'EOF'\nBEGIN;\nTRUNCATE users;\n\\copy notes to stdout; COMMIT;\nROLLBACK;\nEOF":                                                                               "sql",
		"psql -h db.example.com shop <<'EOF'\nBEGIN;\nTRUNCATE users;\n\\copy notes to '/tmp/n'\nROLLBACK;\nEOF":                                                                                      "",
		"psql -h localhost shop_dev <<'EOF'\n\\copy users TO '/tmp/u.csv'\nTRUNCATE users;\nEOF":                                                                                                      "sql",
		"psql -h localhost -d shop_dev <<'EOF'\nSELECT format('DROP TABLE %I', tablename) FROM pg_tables\n\\gexec\nEOF":                                                                               "",
		"psql -h db.example.com -d shop_dev <<'EOF'\nSELECT format('DROP TABLE %I', tablename) FROM pg_tables\n\\gexec\nEOF":                                                                          "sql",
		"psql shop <<'EOF'\n\\c postgres://a@db.example.com/shop\nSELECT format('DROP TABLE %I', tablename) FROM pg_tables\n\\gexec\nEOF":                                                             "sql",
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
		"open":    strings.Repeat("k.execute \"select 1\" + ", 10_000),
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
