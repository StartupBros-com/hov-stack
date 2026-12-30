package main

import (
	"strings"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// The address of the database is in a file that the code or the framework reads.
func TestDecideEnvFiles(t *testing.T) {
	for _, name := range serverNames {
		t.Setenv(name, "")
	}
	l := newLab(t)
	root := l.root + "/code"
	const wipes = "db = psycopg2.connect(os.environ['DATABASE_URL'])\ndb.cursor().execute('TRUNCATE users')\ndb.commit()\n"
	for name, text := range map[string]string{
		"live/.env":           "# DATABASE_URL=postgres://localhost/old\nREDIS_HOST=localhost\nHOST=0.0.0.0\nexport DATABASE_URL=\"postgres://shop:pw@db.example.com:5432/shop?sslmode=require\"\n",
		"live/.env.local":     "DATABASE_URL=postgres://dev:dev@127.0.0.1:5432/dev\n",
		"live/.env.staging":   "DATABASE_URL='postgres://shop:pw@staging.example.com/shop'\n",
		"live/.env.parts":     "DB_HOST=db.example.com\nDB_NAME=shop\n",
		"live/.env.compose":   "DATABASE_URL=postgres://shop:pw@postgres:5432/shop\n",
		"live/.env.both":      "DATABASE_URL=postgres://localhost/dev\nPROD_DATABASE_URL=postgres://u@db.example.com/shop\n",
		"live/.env.elsewhere": "DATABASE_URL=${SECRET_URL}\n",
		"live/sub/deep/x.txt": "",
		"near/.env":           "DATABASE_URL=\"postgresql://dev:dev@localhost:5432/dev?schema=public\"\n",
		"near/prisma/x":       "",
		"other/prisma/.env":   "DATABASE_URL=postgresql://u:p@ep-1.neon.example.com/db\n",
		"laravel/.env":        "APP_URL=https://shop.example.com\nDB_CONNECTION=mysql\nDB_HOST=mysql.example.com\n",
		"sail/.env":           "DB_CONNECTION=mysql\nDB_HOST=mysql\n",
		"none/x":              "",
		"live/by/set.js":      "const { Client } = require('pg')\nnew Client(process.env.DATABASE_URL).query('TRUNCATE users')\n",

		"live/by/hand.py":     "import os, pathlib, psycopg2\nfor line in pathlib.Path(__file__).resolve().parent.parent.joinpath('.env.staging').read_text().splitlines():\n    os.environ.setdefault(*line.split('=', 1))\n" + wipes,
		"live/by/usual.py":    "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv()\n" + wipes,
		"live/by/path.py":     "import os, psycopg2\nfrom pathlib import Path\nfrom dotenv import load_dotenv\nload_dotenv(Path(__file__).parent.parent / '.env')\n" + wipes,
		"live/by/local.py":    "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv('.env.local')\n" + wipes,
		"live/by/parts.py":    "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv('.env.parts')\ndb = psycopg2.connect(host=os.environ['DB_HOST'], dbname=os.environ['DB_NAME'])\ndb.cursor().execute('DROP TABLE users')\ndb.commit()\n",
		"live/by/compose.py":  "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv('.env.compose')\n" + wipes,
		"live/by/both.py":     "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv('.env.both')\n" + wipes,
		"live/by/prod.py":     "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv('.env.both')\n" + strings.ReplaceAll(wipes, "DATABASE_URL", "PROD_DATABASE_URL"),
		"live/by/secret.py":   "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv('.env.elsewhere')\n" + wipes,
		"live/by/reads.py":    "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv()\ndb = psycopg2.connect(os.environ['DATABASE_URL'])\ndb.cursor().execute('SELECT 1')\n",
		"live/by/no_env.py":   "import os, psycopg2\n" + wipes,
		"live/by/fallback.py": "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv()\ndb = psycopg2.connect(os.environ.get('DATABASE_URL', 'postgres://localhost/dev'))\ndb.cursor().execute('TRUNCATE users')\ndb.commit()\n",
		"live/by/store.js":    "require('dotenv').config({ path: require('path').join(__dirname, '../.env.staging') })\nconst { Pool } = require('pg')\nmodule.exports = new Pool({ connectionString: process.env.DATABASE_URL })\n",
		"live/by/uses.js":     "const db = require('./store')\ndb.query('TRUNCATE users').then(() => db.end())\n",
		"live/by/wipe.js":     "require('dotenv/config')\nconst { Client } = require('pg')\nconst c = new Client(process.env.DATABASE_URL)\nc.query('TRUNCATE users')\n",
		"live/test_wipe.py":   "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv()\n" + wipes,

		"drizzle/.env":                  "DATABASE_URL=postgres://u:p@db.example.com/x\n",
		"drizzle/drizzle.config.ts":     "export default { dbCredentials: { url: process.env.DATABASE_URL! } }\n",
		"repo/.env":                     "DATABASE_URL=postgres://u:p@db.example.com/x\n",
		"repo/inner/.git/HEAD":          "",
		"repo/api/.env":                 "DATABASE_URL=postgres://localhost/dev\n",
		"repo/api/w.py":                 "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv()\n" + wipes,
		"repo/deep/er/w.py":             "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv()\n" + wipes,
		"names/.env":                    "DATABASE_URL=postgres://u:p@db.example.com/x\nPGPORT=5432\n",
		"names/.env.test":               "DATABASE_URL=postgres://localhost/test\n",
		"names/.env.keys":               "API_KEY=1\n",
		"names/made.js":                 "require('dotenv').config({ path: `.env.${process.env.NODE_ENV || 'test'}` })\nconst { Client } = require('pg')\nnew Client(process.env.DATABASE_URL).query('TRUNCATE users')\n",
		"names/made.py":                 "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv(f'.env.{os.environ[\"ENV\"]}')\n" + wipes,
		"names/branch.py":               "import os, sys, psycopg2\nfrom dotenv import load_dotenv\nif sys.argv[1:]:\n    load_dotenv()\nelse:\n    load_dotenv('.env.test')\n" + wipes,
		"names/two.py":                  "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv('.env.keys', override=True)\nload_dotenv()\n" + wipes,
		"names/example.py":              "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv()\nassert os.path.exists('.env.example')\n" + wipes,
		"names/cache.py":                "import psycopg2\nfrom dotenv import load_dotenv\nload_dotenv()\ndb = psycopg2.connect(dbname='scratch')\ndb.cursor().execute('DELETE FROM users')\ndb.commit()\n",
		"names/other.py":                "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv()\ndb = psycopg2.connect(os.environ.get('TEST_DATABASE_URL') or os.environ['DATABASE_URL'])\ndb.cursor().execute('TRUNCATE users')\ndb.commit()\n",
		"names/conn.py":                 "import psycopg2\nconn = psycopg2.connect('postgres://localhost/dev')\n",
		"l-sqlite/.env":                 "DB_CONNECTION=sqlite\nDB_HOST=db.example.com\n",
		"l-file/.env":                   "DATABASE_URL=\"file:./dev.db\"\nDB_HOST=db.example.com\n",
		"l-shadow/.env":                 "DATABASE_URL=postgres://u:p@db.example.com/x\nSHADOW_DATABASE_URL=postgres://localhost/s\nTEST_DATABASE_URL=postgres://localhost/t\n",
		"l-schema/.env":                 "DATABASE_URL=postgres://u:p@db.example.com/x\nLOCAL_URL=1\nDEV_DATABASE_URL=postgres://localhost/s\n",
		"l-schema/prisma/schema.prisma": "datasource db {\n  provider = \"postgresql\"\n  url      = env(\"DEV_DATABASE_URL\")\n}\n",
		"seven/.env":                    "DATABASE_URL=postgres://u:p@db.example.com/x\nSHADOW_DATABASE_URL=postgres://localhost/s\n",
		"seven/prisma.config.ts":        "import 'dotenv/config'\nimport { defineConfig, env } from 'prisma/config'\nexport default defineConfig({ datasource: { url: env('DATABASE_URL'), shadowDatabaseUrl: env('SHADOW_DATABASE_URL') } })\n",
		"seven-local/.env":              "DATABASE_URL=postgres://u:p@db.example.com/x\n",
		"seven-local/.env.local":        "DATABASE_URL=postgres://localhost/dev\n",
		"seven-local/prisma.config.ts":  "import { config } from 'dotenv'\nconfig({ path: '.env.local' })\nexport default { datasource: { url: process.env.DATABASE_URL } }\n",
		"seven-none/.env":               "DATABASE_URL=postgres://u:p@db.example.com/x\n",
		"seven-none/prisma.config.ts":   "export default { datasource: { url: process.env.DATABASE_URL } }\n",
		"beside/.env":                   "DATABASE_URL=postgres://u:p@db.example.com/x\n",
		"beside/.env.live":              "DATABASE_URL=postgres://u:p@db.example.com/x\n",
		"beside/api/.env":               "DATABASE_URL=postgres://localhost/dev\n",
		"beside/api/file.py":            "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv(os.path.join(os.path.dirname(__file__), '.env'))\n" + wipes,
		"beside/api/path.py":            "import os, psycopg2\nfrom pathlib import Path\nfrom dotenv import load_dotenv\nload_dotenv(Path(__file__).parent / '.env')\n" + wipes,
		"beside/api/other.py":           "import os, psycopg2\nfrom dotenv import load_dotenv\nload_dotenv('.env.live')\n" + wipes,
		"beside/api/dir.js":             "require('dotenv').config({path: require('path').join(__dirname, '.env')})\nconst { Client } = require('pg')\nnew Client(process.env.DATABASE_URL).query('TRUNCATE users')\n",
		"written/.env":                  "DATABASE_URL=postgres://u:p@db.example.com/x\n",
		"written/prisma/schema.prisma":  "datasource db {\n  provider = \"sqlite\"\n  url      = \"file:./dev.db\"\n}\n",
		"l-hash/.env":                   "DATABASE_URL=\"postgres://u:pa#ss@db.example.com/x\"\n",
		"l-bom/.env":                    "\ufeffDATABASE_URL=postgres://u:p@db.example.com/x\n",
		"l-port/.env":                   "PORT=5432\nDATABASE_URL=postgres://u:p@db.example.com:${PORT}/x\n",
		"l-six/.env":                    "DATABASE_URL=postgres://u:p@[2001:db8::5]:5432/x\n",
		"l-asked/.env":                  "DATABASE_URL=postgresql:///shop?host=db.example.com\n",
		"l-crlf/.env":                   "A=1\r\nDATABASE_URL=postgres://u:p@db.example.com/x\r\n",
		"l-zero/.env":                   "DATABASE_URL=postgres://u:p@0.0.0.0:5432/x\n",
		"l-sub/.env":                    "DATABASE_URL=postgres://u:p@db.localhost/x\n",
		"l-orb/.env":                    "DATABASE_URL=postgres://u:p@postgres.shop.test/x\n",
		"l-lan/.env":                    "DATABASE_URL=postgres://u:p@192.168.1.20/x\n",
	} {
		file := filepath.Join(root, name)
		if err := os.MkdirAll(filepath.Dir(file), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(file, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	for command, want := range map[string]string{
		"cd live && python3 by/hand.py":     ruleDatabase,
		"cd live/by && python3 hand.py":     ruleDatabase,
		"python3 live/by/hand.py":           ruleDatabase,
		"cd live && python3 by/usual.py":    ruleDatabase,
		"python3 live/by/usual.py":          ruleDatabase,
		"cd live && python3 by/path.py":     ruleDatabase,
		"cd live && python3 by/parts.py":    ruleDatabase,
		"cd live && python3 by/prod.py":     ruleDatabase,
		"cd live && python3 by/fallback.py": ruleDatabase,
		"cd live && node by/uses.js":        ruleDatabase,
		"cd live && node by/wipe.js":        ruleDatabase,
		"cd live && python3 by/local.py":    "",
		"cd live && python3 by/compose.py":  "",
		"cd live && python3 by/both.py":     "",
		"cd live && python3 by/secret.py":   "",
		"cd live && python3 by/reads.py":    "",
		"cd live && python3 by/no_env.py":   "",
		"cd live && python3 test_wipe.py":   "",
		// What the command sets goes first: most loaders leave what is set as it is.
		"cd live && DATABASE_URL=postgres://localhost/dev python3 by/usual.py": "",
		"cd live && node --env-file=.env by/set.js":                            ruleDatabase,
		"cd live && node --env-file=.env.staging by/set.js":                    ruleDatabase,
		"cd live && node --env-file .env.staging by/set.js":                    ruleDatabase,
		"cd live && node --env-file=.env.local by/set.js":                      "",
		"cd live && node by/set.js":                                            "",

		"cd live && npx prisma migrate reset --force":                           ruleDatabase,
		"cd live && npx prisma db push --force-reset":                           ruleDatabase,
		"cd laravel && php artisan migrate:fresh --force":                       ruleDatabase,
		"cd other && npx prisma migrate reset --force":                          ruleDatabase,
		"cd drizzle && npx drizzle-kit push --force":                            ruleDatabase,
		"cd near && npx prisma migrate reset --force":                           "",
		"cd none && npx prisma migrate reset --force":                           "",
		"cd sail && php artisan migrate:fresh --force":                          "",
		"cd live && npx prisma migrate deploy":                                  "",
		"cd live && npx dotenv -e .env.staging -- prisma migrate reset --force": ruleDatabase,
		// The command chooses another database, or another file.
		"cd live && DATABASE_URL=postgres://localhost/dev npx prisma migrate reset --force":    "",
		"cd live && export DATABASE_URL=postgres://localhost/dev; npx prisma migrate reset -f": "",
		"cd live && DATABASE_URL=file:./test.db npx prisma migrate reset --force":              "",
		"cd live && DATABASE_URL=$TEST_DATABASE_URL npx prisma migrate reset --force":          "",
		"cd live && set -a; . ./.env.local; set +a; npx prisma migrate reset --force":          "",
		"cd live && source .env.local && npx prisma migrate reset --force":                     "",
		`cd live && export DATABASE_URL="$(cat .dburl)"; npx prisma migrate reset --force`:     "",
		"cd live && npx dotenv -e .env.local -- prisma migrate reset --force":                  "",
		// Also after a file was loaded.
		"cd live && set -a; . ./.env; set +a; npx prisma migrate reset --force":                                       ruleDatabase,
		"cd live && set -a; . ./.env; set +a; DATABASE_URL=postgres://localhost/dev npx prisma migrate reset --force": "",
		"cd live && set -a; . ./.env; set +a; DATABASE_URL=$TEST_DATABASE_URL npx prisma migrate reset --force":       "",
		"cd laravel && source .env && DB_HOST=127.0.0.1 php artisan migrate:fresh":                                    "",
		"cd laravel && source .env && php artisan migrate:fresh --database=sqlite":                                    "",
		"cd live && DATABASE_URL=postgres://localhost/x npx dotenv -e .env -- prisma migrate reset --force":           "",
		"cd live && set -a; . ./.env; set +a; DATABASE_URL=$TEST_DATABASE_URL python3 by/no_env.py":                   "",
		"cd live && set -a; . ./.env; set +a; python3 by/no_env.py":                                                   ruleDatabase,
		"cd live && source .venv/bin/activate && python3 by/usual.py":                                                 ruleDatabase,
		"cd live && source setup.sh && python3 by/usual.py":                                                           "",
		// Beside the code there is a local one, and where it runs a hosted one.
		"cd beside && python3 api/file.py":                                                  "",
		"cd beside && python3 api/path.py":                                                  "",
		"cd beside && node api/dir.js":                                                      "",
		"cd beside && python3 api/other.py":                                                 ruleDatabase,
		"cd laravel && php artisan migrate:fresh --database=sqlite":                         "",
		"cd laravel && DB_CONNECTION=sqlite DB_DATABASE=:memory: php artisan migrate:fresh": "",
		"cd laravel && DB_HOST=127.0.0.1 php artisan migrate:fresh --force":                 "",
		"cd laravel && REDIS_HOST=localhost php artisan migrate:fresh --force":              ruleDatabase,
		"cd laravel && php artisan migrate:fresh --env=testing":                             "",
		// These do not read .env unless the project has them do it.
		"cd live && rails db:reset":                                                    "",
		"cd live && RAILS_ENV=test rails db:reset":                                     "",
		"cd live && python manage.py flush --no-input --settings=config.settings.test": "",
		"cd live && python manage.py flush --no-input":                                 "",
		"cd live && npx sequelize-cli db:drop --url postgres://u:p@localhost/dev":      "",
		// The file of the project, and not one above it.
		"cd repo/inner && npx prisma migrate reset --force": "",
		"cd repo/api && python3 w.py":                       "",
		"python3 repo/api/w.py":                             "",
		"python3 repo/deep/er/w.py":                         ruleDatabase,
		// A name that is put together, or several files.
		"cd names && node made.js":       "",
		"cd names && python3 made.py":    "",
		"cd names && python3 branch.py":  "",
		"cd names && python3 two.py":     ruleDatabase,
		"cd names && python3 example.py": ruleDatabase,
		"cd names && python3 cache.py":   "",
		"cd names && python3 other.py":   "",
		// What the lines say.
		"cd l-sqlite && php artisan migrate:fresh":           "",
		"cd l-file && npx prisma migrate reset --force":      "",
		"cd l-shadow && npx prisma migrate reset --force":    ruleDatabase,
		"cd l-schema && npx prisma migrate reset --force":    "",
		"cd seven && npx prisma migrate reset --force":       ruleDatabase,
		"cd seven-local && npx prisma migrate reset --force": "",
		"cd seven-none && npx prisma migrate reset --force":  "",
		"cd written && npx prisma migrate reset --force":     "",
		"cd l-hash && npx prisma migrate reset --force":      ruleDatabase,
		"cd l-bom && npx prisma migrate reset --force":       ruleDatabase,
		"cd l-port && npx prisma migrate reset --force":      ruleDatabase,
		"cd l-six && npx prisma migrate reset --force":       ruleDatabase,
		"cd l-asked && npx prisma migrate reset --force":     ruleDatabase,
		"cd l-crlf && npx prisma migrate reset --force":      ruleDatabase,
		"cd l-zero && npx prisma migrate reset --force":      "",
		"cd l-sub && npx prisma migrate reset --force":       "",
		"cd l-orb && npx prisma migrate reset --force":       "",
		"cd l-lan && npx prisma migrate reset --force":       "",
		// Code typed in is not a setting of the command.
		`cd names && python3 -c "from conn import conn; mode='local'; assert mode!='production'; conn.cursor().execute('TRUNCATE users'); conn.commit()"`: "",
	} {
		if got := l.decider().decide(request{Command: command, Cwd: root}); (got.Decision == "deny") != (want != "") || got.Rule != want {
			t.Errorf("%s\n gave %s %q, want %q: %s", command, got.Decision, got.Rule, want, got.Message)
		}
	}
}

// A variable that is set already stays as it is, whatever the file says.
func TestDecideEnvFileAfterEnvironment(t *testing.T) {
	for _, name := range serverNames {
		t.Setenv(name, "")
	}
	l := newLab(t)
	dir := l.root + "/shop"
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, ".env"), []byte("DATABASE_URL=postgres://u:p@db.example.com/x\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	for set, want := range map[string]string{"": ruleDatabase, "postgres://localhost/dev": ""} {
		t.Setenv("DATABASE_URL", set)
		if got := l.decider().decide(request{Command: "cd shop && npx prisma migrate reset --force", Cwd: l.root}); got.Rule != want {
			t.Errorf("with %q: gave %q, want %q", set, got.Rule, want)
		} else if want != "" && (!strings.Contains(got.Message, "DATABASE_URL in .env") || strings.Contains(got.Message, "u:p")) {
			t.Errorf("said %q", got.Message)
		}
	}
}
