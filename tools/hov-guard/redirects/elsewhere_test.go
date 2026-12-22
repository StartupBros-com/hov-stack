package main

import "testing"

// What a database, a container's volume or a repository on GitHub held has no copy on
// this machine.
func TestDecideDataElsewhere(t *testing.T) {
	l := newLab(t)
	l.check(t, []decideCase{
		{"a linked database", "", "supabase db reset --linked", ruleDatabase, "", "fixed"},
		{"a remote database", "", "supabase db reset --remote", ruleDatabase, "", "fixed"},
		{"a remote database by name", "", "supabase db reset --remote=abcd --yes", ruleDatabase, "", "fixed"},
		{"a database by address", "", `supabase db reset --db-url "$DB_URL"`, ruleDatabase, "", "fixed"},
		{"a database by project, through npx", "", "npx --yes supabase@latest db reset --project-ref=abcd", ruleDatabase, "", "fixed"},
		{"through pnpm, with an option first", "", "pnpm exec supabase --workdir app db reset --linked", ruleDatabase, "", "fixed"},
		{"an option between the words", "", "supabase db --linked reset", ruleDatabase, "", "fixed"},
		{"a whole project", "", "supabase projects delete abcd", ruleDatabase, "", "fixed"},
		{"the local database", "", "supabase db reset", "", "", ""},
		{"the local database, said so", "", "supabase db reset --local --no-seed", "", "", ""},
		{"the local database by address", "", "supabase db reset --db-url postgresql://postgres:postgres@127.0.0.1:54322/postgres", "", "", ""},
		{"a push", "", "supabase db push --linked", "", "", ""},
		{"its help", "", "supabase db reset --linked --help", "", "", ""},
		{"a script that only mentions it", "", "pnpm run reset -- supabase db reset --linked", "", "", ""},
		{"dropdb", "", "dropdb app", ruleDatabase, "", "override"},
		{"dropdb as another user", "", "sudo -u postgres dropdb --if-exists app", ruleDatabase, "", "override"},
		{"dropdb of a database asked for by name", "", "HOV_GUARD_REMOVE=app_test dropdb app_test", "", "", ""},
		{"dropdb of another one", "", "HOV_GUARD_REMOVE=app_test dropdb app", ruleDatabase, "", "override"},
		{"dropdb help", "", "dropdb --help", "", "", ""},

		{"a volume", "", "docker volume rm app_db", ruleVolume, "", "override"},
		{"a volume in another context", "", "docker --context lab volume remove -f app_db", ruleVolume, "", "override"},
		{"a volume asked for by name", "", "HOV_GUARD_REMOVE=app_db docker volume rm app_db", "", "", ""},
		{"two, both asked for", "", "HOV_GUARD_REMOVE=a:b docker volume rm a b", "", "", ""},
		{"two, one asked for", "", "HOV_GUARD_REMOVE=a docker volume rm a b", ruleVolume, "", "override"},
		{"every volume", "", "HOV_GUARD_REMOVE=a docker volume rm $(docker volume ls -q)", ruleVolume, "", "override"},
		{"unused volumes", "", "docker volume prune -af", ruleVolume, "", "override"},
		{"compose down with its volumes", "", "docker compose -f dev.yml down -v", ruleVolume, "", "override"},
		{"the older compose", "", "docker-compose down --volumes --remove-orphans", ruleVolume, "", "override"},
		{"a full prune", "", "docker system prune -af --volumes", ruleVolume, "", "override"},
		{"compose down", "", "docker compose down --remove-orphans", "", "", ""},
		{"compose down with its images", "", "docker compose down --rmi local", "", "", ""},
		{"a prune that leaves volumes", "", "docker system prune -af", "", "", ""},
		{"a prune told to leave them", "", "docker system prune -af --volumes=false", "", "", ""},
		{"a volume list", "", "docker volume ls -q", "", "", ""},
		{"a container that mounts one", "", "docker run --rm -v app_db:/data alpine ls /data", "", "", ""},
		{"a container", "", "docker rm -f web", "", "", ""},
		{"volume help", "", "docker volume rm --help", "", "", ""},

		{"a repository by its address", "", "gh api -X DELETE repos/example/site", ruleRepo, "", "fixed"},
		{"the method after it", "", "gh api /repos/example/site --method=delete", ruleRepo, "", "fixed"},
		{"the method attached, a full address", "", "gh api -XDELETE https://api.github.com/repos/example/site", ruleRepo, "", "fixed"},
		{"this repository", "", "gh api -H 'Accept: x' --method DELETE repos/:owner/:repo", ruleRepo, "", "fixed"},
		{"repositories in a loop", "", `for r in a b; do gh api -X DELETE "repos/example/$r"; done`, ruleRepo, "", "fixed"},
		{"an owner and a name in one", "", `gh api -X DELETE "repos/$R"`, ruleRepo, "", "fixed"},
		{"a branch", "", "gh api -X DELETE repos/example/site/git/refs/heads/old", "", "", ""},
		{"a branch in a named repository", "", `gh api -X DELETE "repos/$R/git/refs/heads/$b"`, "", "", ""},
		{"reading it", "", "gh api repos/example/site", "", "", ""},
		{"a field that says delete", "", "gh api repos/example/site -X PATCH -f note=DELETE", "", "", ""},
		{"a header that names one", "", "gh api -X DELETE -H repos/example/site user/following/x", "", "", ""},
	})
}
