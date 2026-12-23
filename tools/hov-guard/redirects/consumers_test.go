package main

import (
	"slices"
	"testing"
)

func TestComposeRemoval(t *testing.T) {
	for _, cmd := range []string{
		`docker compose down -v`,
		`docker-compose -f example.yml down --volumes`,
		`docker --context sample compose --ansi never --profile=blue -p demo -f a -f b rm -fsv`,
		`docker compose --env-file dev.env down --rmi local`,
		`docker compose -fdemo.yml down --rmi=all`,
		`docker compose down --timeout 3 -v`,
		`docker compose --dry-run=false down --volumes=true`,
		`docker system prune -a`,
	} {
		if got := assess(cmd); !slices.Contains(got.Loss, "infrastructure") {
			t.Errorf("%q: %+v", cmd, got)
		}
	}
	for _, cmd := range []string{
		`docker compose --file down config --volumes`,
		`docker compose -f down -v`,
		`docker compose down --file -v`,
		`docker compose down --project-name=--volumes`,
		`docker compose down -- --volumes`,
		`docker compose down --volumes=false`,
		`docker compose --dry-run down -v`,
		`docker compose rm -sv --dry-run`,
		`docker compose down -v --help`,
		`docker-compose down --remove-orphans`,
		`docker compose up --renew-anon-volumes`,
		`docker compose logs rm -v`,
		`docker compose down --rmi invalid`,
		`docker compose "$action" --volumes`,
		`docker compose run demo echo down -v`,
		`docker system df prune`,
		`docker system prune --help`,
	} {
		if got := assess(cmd); got.Assessment != "review" {
			t.Errorf("%q: %+v", cmd, got)
		}
	}
}

func TestSQLInputs(t *testing.T) {
	for _, cmd := range []string{
		`psql -d demo -X -v ON_ERROR_STOP=1 -c 'DROP TABLE IF EXISTS example;'`,
		`psql --command='SELECT 1; /*test*/ TrUnCaTe table example'`,
		`psql -c 'SELECT 1' -Atc'DROP SCHEMA example CASCADE'`,
		`docker exec --user demo db psql -U role -c 'DROP DATABASE example'`,
		`docker compose -f demo.yaml exec -T db psql -c 'TRUNCATE example'`,
		`mysql -u role -D demo -e 'DELETE FROM example'`,
		`mariadb --execute='DROP TABLE example'`,
		`sqlite3 demo.db 'delete from main.example;'`,
		`psql <<< 'DROP TABLE example;'`,
		"psql <<'QUERY'\n-- comment\nDROP /* note */ TABLE example;\nQUERY",
		`printf '%s\n' 'DROP TABLE example;' | psql -d demo`,
		`echo 'DELETE FROM example;' | docker exec -i demo psql`,
		`printf '%s' 'DROP ' 'TABLE example;' | psql -f -`,
	} {
		checkEffect(t, cmd, "sql")
		if got := assess(cmd); !slices.Contains(got.Loss, "sql") {
			t.Errorf("%q: %+v", cmd, got)
		}
	}
}

func TestSQLDataIsNotAStatement(t *testing.T) {
	for _, cmd := range []string{
		`psql -d 'DROP TABLE example' -c 'SELECT 1'`,
		`psql -v label='DELETE FROM demo' -c 'SELECT 1'`,
		`psql -f 'DROP TABLE example'`,
		`psql -c "SELECT '; DROP TABLE example;'"`,
		`psql -c 'SELECT $$; DROP TABLE example;$$'`,
		`psql -c 'SELECT 1 /* ; DROP TABLE example; */'`,
		`psql -c 'DELETE FROM example WHERE active'`,
		`psql -c 'EXPLAIN DELETE FROM example'`,
		`psql -c "$sql"`,
		`psql -- -c 'DROP TABLE example'`,
		`mysql -D 'DROP TABLE example'`,
		`sqlite3 'DELETE FROM example'`,
		`docker exec db echo 'DROP TABLE example'`,
		`echo 'DROP TABLE example' | psql -c 'SELECT 1'`,
		`echo 'DROP TABLE example' | psql < file`,
		`echo 'DROP TABLE example' > /dev/null | psql`,
		`echo 'DROP TABLE example' | docker exec demo psql`,
		`echo 'DROP TABLE example' | psql -f script.sql`,
		`echo 'DROP TABLE example' | psql <<< 'SELECT 1'`,
		`psql 3<<< 'DROP TABLE example'`,
		`psql <<< 'DROP TABLE example' < script.sql`,
		`psql -c 'SELECT 1' <<< 'DROP TABLE example'`,
		`cat script.sql | psql`,
	} {
		checkEffect(t, cmd, "")
		if got := assess(cmd); got.Assessment != "review" {
			t.Errorf("%q: %+v", cmd, got)
		}
	}
	got := assess(`echo 'DROP TABLE example;' | grep TABLE`)
	if got.Assessment != "routine" {
		t.Fatal(got)
	}
}

func TestConsumerOptionsAndDialect(t *testing.T) {
	for _, tc := range []struct{ src, level string }{
		{`psql -c 'DROP TABLE IF EXISTS example;' -- demo`, "loss"},
		{`docker system prune --filter 'until=24h'`, "loss"},
		{`docker system prune --filter=label=demo -f`, "loss"},
		{`docker volume rm --help`, "review"},
		{`docker volume rm -- --help`, "loss"},
		{`sqlite3 demo.db 'TRUNCATE TABLE example'`, "review"},
		{`sqlite3 demo.db 'DROP DATABASE example'`, "review"},
		{`docker compose exec --interactive=false db psql -c 'DROP TABLE demo'`, "loss"},
		{`echo 'DROP TABLE demo' | docker compose exec --interactive=false db psql`, "review"},
		{`docker compose exec --no-tty db psql -c 'DROP TABLE demo'`, "loss"},
	} {
		if got := assess(tc.src); got.Assessment != tc.level {
			t.Errorf("%q: %+v, want %s", tc.src, got, tc.level)
		}
	}
}

func TestSQLSignalsCompose(t *testing.T) {
	got := assess(`psql -c 'DROP TABLE demo' -f file.sql; docker compose down -v; cat > "$output"`)
	if !slices.Equal(got.Loss, []string{"infrastructure", "sql"}) || !slices.Contains(got.Review, "sql") || !slices.Contains(got.Review, "dynamic_output") {
		t.Fatal(got)
	}
}
