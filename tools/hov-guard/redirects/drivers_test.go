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
		"odd.py": pg + "rep(\"\"\"a \"\"\"\n\"\"\"b\"\"\")\nx = 'one' `two` 'three' + 'four\n",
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
	long := pg + strings.Repeat("x = 'a' + b + \"c\" 'd' `e` + f('g')\n", 20_000)
	began := time.Now()
	texts(long, true)
	texts(long, false)
	if took := time.Since(began); took > 2*time.Second {
		t.Errorf("reading %d characters of code took %s", len(long), took)
	}
}
