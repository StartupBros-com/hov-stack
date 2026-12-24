package main

import (
	"fmt"
	"net"
	"regexp"
	"slices"
	"strings"
	"unicode"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// A delete by a tool or at an address that no rule here knows by name. The command line
// tools of hosted services and their web APIs are made of the same few words: a thing that
// holds data, and a verb that ends it. `nats stream rm ORDERS`, `snow object drop database
// SALES`, `aws sqs delete-queue`, `DELETE /v1/projects/p1`, `mutation { volumeDelete(...) }`.
// One of those is refused until HOV_GUARD_REMOVE names what it deletes.
//
// A single record, a rule, a member or a deployment is not in the list: the thing it is
// part of stays, and agents remove those all day.

func set(list string) map[string]bool {
	all := map[string]bool{}
	for _, word := range strings.Fields(list) {
		all[word] = true
	}
	return all
}

var (
	endings = set("delete del destroy drop purge rm remove erase wipe terminate truncate clear empty flush teardown")
	// Said of nothing in particular, these take down all a configuration made.
	wholesale = set("destroy teardown")
	holders   = set(`account app application archive backup bucket catalog cluster collection customer database dataset
		datastore db disk droplet environment env index instance keyspace keyvaluemap
		metastore mongodb mysql namespace org organisation organization postgres project queue redis repo repository schema secret server service
		site snapshot space stage store stream table tenant topic vault vhost vm volume warehouse wiki workspace zone`)
	// A word in front of the verb that makes what follows text or a name: `hov-search search
	// delete project`, `stripe products create --name "drop table"`.
	speaks = set(`add apply ask commit config create docs echo edit explain find get grep help info list log ls new note print
		output plan reply run say search send set show state template test update`)
	commandWord = regexp.MustCompile(`^[a-z][a-z0-9]*(?:[-_:][a-z0-9]+)*$`)
	between     = regexp.MustCompile(`[-_:]`)
	otherPlural = map[string]string{"indices": "index", "indexes": "index", "repositories": "repository"}

	// Programs whose words mean something else, or that work on this machine: they have a
	// rule of their own, or what they remove is made again from a file of the project.
	ofThisMachine = set(`adb alembic ant apk apt apt-get artisan at bash brew bun bundle cargo cat claude cmake code codex
		colima composer compute-pool conda cordova crontab cursor dagger dbmate dbt ddev deno diesel direnv dnf docker duckdb awslocal tflocal
		docker-compose dotnet drizzle-kit echo electron emacs expo fd find firebase-tools flatpak flutter flyway gem
		gemini git git-lfs go goose gradle gradlew grep hg hov hov-search java jj jq just k3d kill kind lando launchctl
		limactl liquibase loginctl make mamba man manage.py migrate mise mix multipass mvn mvnw nebius nerdctl nix
		nix-env node npm nvm nx omp osascript pacman papercut pdm perl php pip pip3 pipx pkill pnpm podman podman-compose
		poetry port prisma printf psql pyenv pytest python python3 rails rake rg ruby rustup screen sed sequelize
		sequelize-cli sh snap sqlx swift symfony systemctl task tmux turbo type typeorm uv vagrant vastai vboxmanage
		vim vitest which xcodebuild xcrun yarn yum zellij zsh`)
)

// singular gives a thing that holds data by its plain name, "" for any other word.
func singular(word string) string {
	if holders[word] {
		return word
	}
	if one := otherPlural[word]; one != "" {
		return one
	}
	if one := strings.TrimSuffix(word, "s"); holders[one] {
		return one
	}
	return ""
}

// thing reads a name of one or more parts, such as db-instance, by its last one: a
// bucket-policy is a policy.
func thing(parts []string) string {
	if len(parts) == 0 || slices.Contains(parts, "from") { // remove-account-from-organization
		return ""
	}
	last := singular(parts[len(parts)-1])
	if last == "" || last == "account" && slices.Contains(parts, "service") {
		return ""
	}
	return strings.Join(append(slices.Clone(parts[:len(parts)-1]), last), " ")
}

// ended finds what a command ends, and how many of its words say so. A word behind an
// option can be that option's value: it is read as one when it makes no sense otherwise.
func (l line) ended() (what string, used int) {
	if what, used = ending(l.words, l.behind); what != "" || !slices.Contains(l.behind, true) {
		return what, used
	}
	var words []string
	var at []int
	for i, word := range l.words {
		if !l.behind[i] {
			words, at = append(words, word), append(at, i)
		}
	}
	if what, used = ending(words, make([]bool, len(words))); used > 0 {
		used = at[min(used, len(at))-1] + 1
	}
	return what, used
}

func ending(words []string, behind []bool) (what string, used int) {
	for i, word := range words[:min(5, len(words))] {
		if !commandWord.MatchString(word) || speaks[word] {
			return "", 0
		}
		if parts := between.Split(word, -1); len(parts) > 1 {
			switch {
			case endings[parts[0]]: // delete-db-instance
				return thing(parts[1:]), i + 1
			case endings[parts[len(parts)-1]]: // apps:destroy
				return thing(parts[:len(parts)-1]), i + 1
			}
		} else if endings[word] {
			if i > 0 {
				if what = thing(between.Split(words[i-1], -1)); what != "" {
					return what, i + 1
				}
			}
			if i+1 < len(words) && !behind[i+1] && commandWord.MatchString(words[i+1]) {
				what = thing(between.Split(words[i+1], -1))
			}
			if what == "" && wholesale[word] {
				return all, i + 1
			}
			return what, i + 2
		}
	}
	return "", 0
}

// folders gives the address of a store that a tool deletes everything below:
// `b2 rm -r b2://backups/db`.
func (d *decider) folders(l line) string {
	if !l.has("-r -R --recursive") || l.rehearsed(&usual) || !slices.ContainsFunc(l.words[:min(3, len(l.words))], func(word string) bool { return endings[word] }) {
		return ""
	}
	i := slices.IndexFunc(l.words, func(word string) bool {
		return strings.Contains(word, "://") && !strings.HasPrefix(word, "file:") && !onThisMachine(word)
	})
	if i < 0 {
		return ""
	}
	return l.words[i]
}

// The options that make most tools only say what they would do.
var usual = provider{rehearse: "--dry-run --dryrun --dry_run --what-if --preview --plan --simulate"}

// atHome is an address on this machine handed over in the environment.
var atHome = regexp.MustCompile(`(?i)(\w+)=["']?(?:[a-z][\w+.-]*://)?(?:localhost|127\.0\.0\.1|\[::1\])\b`)

// local reports that a variable of this tool's own points it at this machine: VAULT_ADDR,
// NATS_URL, AWS_ENDPOINT_URL.
func local(name, set string) bool {
	name, _, _ = strings.Cut(name, "-")
	return slices.ContainsFunc(atHome.FindAllStringSubmatch(set, -1), func(m []string) bool {
		return strings.Contains(strings.ToLower(m[1]), name)
	})
}

// all is what a command ends that names no thing: `atmos terraform destroy vpc`.
const all = "all"

func takes(what string) string {
	if what == all {
		return everything
	}
	return "deletes " + withArticle(what) + " with everything in it"
}

func withArticle(what string) string {
	if strings.ContainsRune("aeiou", rune(what[0])) {
		return "an " + what
	}
	return "a " + what
}

// service judges a command that has no rule of its own. spared names the things that this
// tool deletes only when they are empty, or that its provider keeps for some days.
func (d *decider) service(run running, name string, l line, spared []string) {
	if at := d.folders(l); at != "" {
		d.byAnyName(run, name, aFolder, []string{at})
		return
	}
	what, used := l.ended()
	if what == "" && l.has("--delete") {
		what, used = thing(between.Split(name, -1)), 0 // kafka-topics --delete --topic orders
	}
	if what == "" || l.rehearsed(&usual) || slices.ContainsFunc(spared, func(kind string) bool {
		group, thing, both := strings.Cut(kind, "/")
		return !both && (what == kind || strings.HasSuffix(what, " "+kind)) || both && l.words[0] == group && strings.HasSuffix(what, thing)
	}) {
		return
	}
	if local(name, run.set) {
		return
	}
	given := slices.Clone(l.words[min(used, len(l.words)):])
	for _, o := range l.options {
		given = append(given, o.value)
	}
	given = slices.DeleteFunc(given, func(word string) bool { return word == "" })
	if slices.Contains(given, "help") || slices.ContainsFunc(given, here) || slices.ContainsFunc(l.words, here) {
		return
	}
	command := name
	for i, word := range l.words[:min(used, len(l.words))] {
		if commandWord.MatchString(word) && !(l.behind[i] && i == 0) {
			command += " " + word
		}
	}
	d.byAnyName(run, command, takes(what), given)
}

// fetches are the words behind which npm and the others start a tool that is no script.
var fetches = set("exec dlx x")

// unlisted judges a tool that nothing here knows. A program of the project itself, such as
// scripts/projects.sh, is not one.
func (d *decider) unlisted(run running) {
	if runners[run.name] {
		words := readLine(d.spelled(run), nil).words
		name, args := startedIn(run.name, d.spelled(run))
		if !strings.HasSuffix(run.name, "x") && (len(words) == 0 || !fetches[words[0]]) || name == "" || speaks[name] {
			return // a script of the project's own, or npm's own remove
		}
		cut := len(run.raw) - len(args)
		run.name, run.args, run.raw = name, run.args[cut:], run.raw[cut:]
	}
	name := strings.TrimSuffix(run.name, ".sh")
	if ofThisMachine[name] || !commandWord.MatchString(name) || name != run.name && !strings.HasPrefix(name, "kafka-") || d.defined[name] {
		return
	}
	l := readLine(d.spelled(run), nil)
	d.service(run, name, l, nil)
	if !local(name, run.set) && !slices.ContainsFunc(l.words, here) && len(l.words) > 0 && !speaks[l.words[0]] {
		d.handsSQL(l)
	}
}

// takesSQL are the words and the options that a tool is handed SQL behind.
var takesSQL = set("sql query execute exec shell -q -e -c --query --execute --command --sql --statement")

// handsSQL judges the SQL a tool that nothing here knows is given: `snow sql -q "DROP ..."`.
func (d *decider) handsSQL(l line) {
	if !slices.ContainsFunc(l.words, func(word string) bool { return takesSQL[word] }) &&
		!slices.ContainsFunc(l.options, func(o option) bool { return takesSQL[o.name] }) {
		return
	}
	var texts []string
	for _, word := range l.words {
		texts = append(texts, word)
	}
	for _, o := range l.options {
		texts = append(texts, o.value)
	}
	for _, text := range texts {
		if strings.ContainsAny(text, " \n") {
			d.statement(sqlLoss(text, "psql", true))
		}
	}
}

// here reports an address on this machine.
func here(address string) bool {
	if strings.Contains(address, "://") {
		return onThisMachine(address)
	}
	host, _, _ := strings.Cut(address, "/")
	if name, _, err := net.SplitHostPort(host); err == nil {
		return name == "" || strings.EqualFold(name, "localhost") || net.ParseIP(name).IsLoopback()
	}
	return strings.EqualFold(host, "localhost") || net.ParseIP(host).IsLoopback()
}

// byAnyName refuses a removal unless HOV_GUARD_REMOVE holds one of the names the command
// gives. Which of its words is the name, only the tool itself knows.
func (d *decider) byAnyName(run running, command, does string, given []string) {
	example := "<name>"
	for i, word := range given {
		if strings.Contains(word, "://") {
			word = strings.TrimRight(word, "/")
			word = word[strings.LastIndex(word, "/")+1:]
		}
		given[i] = word[strings.LastIndex(word, ":")+1:]
		if example == "<name>" && commandName.MatchString(given[i]) {
			example = given[i]
		}
	}
	if slices.ContainsFunc(given, func(name string) bool { return name != "" && d.onlyAsked(run, []string{name}) }) {
		return
	}
	d.refuse(answer{Rule: ruleCloud}, refused, fmt.Sprintf("`%s` %s.", command, does),
		fmt.Sprintf("To do it on purpose, name what it deletes in front of the command: %s=%s ...", keep.Named, example))
}

var commandName = regexp.MustCompile(`^[\w.@/-]+$`)

var (
	apiVersion = regexp.MustCompile(`^(?:api|rest|v\d[\w.]*|\d+)$`)
	bareHost   = regexp.MustCompile(`^[\w-]+(?:\.[\w-]+)+(?::\d+)?/`)
	// Services that keep an index right below their address.
	searches = regexp.MustCompile(`(?i):(?:9200|9243)$|elastic|opensearch|\.es\.`)
	// Services whose branches are copies of a database, not lines of work in Git.
	branches = regexp.MustCompile(`(?i)neon|planetscale`)
	called   = regexp.MustCompile(`\b([a-z]\w*)\s*\(`)
	idGiven  = regexp.MustCompile(`(?i)id\w*\\*["']?\s*:\s*\\*["']([\w./:-]+)`)
	mutates  = regexp.MustCompile(`\bmutation\b`)
)

// addressed gives what a DELETE at this address ends and its name there, "" when it is one
// record, or a service on this machine.
func addressed(address string) (what, name string) {
	_, rest, schemed := strings.Cut(address, "://")
	if !schemed {
		rest = address
	}
	if end := strings.IndexAny(rest, "?#"); end >= 0 {
		rest = rest[:end]
	}
	host, below, _ := strings.Cut(rest, "/")
	// A host that is not written out may be this machine's; $APP.algolia.net is not.
	if i := strings.LastIndexByte(host, elsewhere); i >= 0 && strings.Count(host[i+1:], ".") < 2 {
		return "", ""
	}
	if host == "" || nearby(host) || strings.HasSuffix(host, "api.github.com") || strings.HasSuffix(host, "api.hetzner.cloud") {
		return "", ""
	}
	parts := slices.DeleteFunc(strings.Split(below, "/"), func(part string) bool { return part == "" })
	n := len(parts)
	if n == 0 {
		return "", ""
	}
	name = parts[n-1]
	if n == 1 && searches.MatchString(host) && (name[0] != '_' || name == "_all") {
		return "index", name
	}
	if what = thing(between.Split(strings.ToLower(name), -1)); what != "" && !strings.HasSuffix(name, "s") && (n == 1 || apiVersion.MatchString(parts[n-2])) {
		return what, name // /v1/project
	}
	what = ""
	if of := strings.ToLower(parts[max(0, n-2)]); n > 1 && (holders[of] || strings.HasSuffix(of, "s") || otherPlural[of] != "") {
		what = thing(between.Split(of, -1))
	}
	if n > 1 && what == "" && parts[n-2] == "branches" && branches.MatchString(host) {
		what = "database branch"
	}
	if n > 2 && what == "" { // /repositories/acme/shop, /queues/vhost/orders
		what = map[string]string{"repositories": "repository", "queues": "queue"}[parts[n-3]]
	}
	return what, name
}

// mutated gives the first call of a GraphQL mutation that ends a thing that holds data, as
// it is written, and what that is.
func mutated(text string) (call, what string) {
	at := mutates.FindStringIndex(text)
	if at == nil {
		return "", ""
	}
	for _, m := range called.FindAllStringSubmatch(text[at[1]:], -1) {
		var parts []string
		from := 0
		for i, r := range m[1] {
			if unicode.IsUpper(r) || r == '_' {
				parts, from = append(parts, strings.ToLower(strings.Trim(m[1][from:i], "_"))), i
			}
		}
		parts = slices.DeleteFunc(append(parts, strings.ToLower(strings.Trim(m[1][from:], "_"))), func(part string) bool { return part == "" || apiVersion.MatchString(part) })
		if len(parts) < 2 {
			continue
		}
		if last := len(parts) - 1; m[1] == "deleteIssue" || m[1] == "deleteDiscussion" { // GitHub's, which has no trash
			what = parts[1]
		} else if endings[parts[0]] {
			what = thing(parts[1:])
		} else if endings[parts[last]] {
			what = thing(parts[:last])
		}
		if what != "" {
			return m[1], what
		}
	}
	return "", ""
}

// asksToEnd judges a request to a web API: a DELETE of what holds data, or a mutation
// that ends it. addresses are where the request goes and texts what it may send.
func (d *decider) asksToEnd(run running, deletes bool, addresses, texts []string) {
	if deletes {
		for _, address := range addresses {
			if what, name := addressed(address); what != "" {
				given := []string{name}
				if strings.ContainsRune(name, elsewhere) {
					given = nil
				}
				d.byAnyName(run, "DELETE .../"+strings.ReplaceAll(name, string(elsewhere), "..."), takes(what), given)
				return
			}
		}
	}
	if len(addresses) == 0 || slices.ContainsFunc(addresses, here) {
		return
	}
	for _, text := range texts {
		if call, what := mutated(text); call != "" {
			given := []string{call}
			for _, id := range idGiven.FindAllStringSubmatch(strings.Join(texts, "\n"), -1) {
				given = append([]string{id[1]}, given...)
			}
			d.byAnyName(run, call, takes(what), given)
			return
		}
	}
}

// request reads what curl, HTTPie, wget and `glab api` are told to ask for.
func (d *decider) request(run running, input shellInputData) {
	args := d.spelled(run)
	deletes, api := false, false
	switch run.name {
	case "http", "https", "xh", "xhs":
		words := slices.DeleteFunc(slices.Clone(args), func(arg string) bool { return strings.HasPrefix(arg, "-") })
		if len(words) < 2 {
			return
		}
		deletes = strings.EqualFold(words[0], "DELETE")
		d.asksToEnd(run, deletes, words[1:2], append(words[2:], input.text()))
		return
	case "glab":
		if len(args) < 2 || args[0] != "api" {
			return
		}
		args, api = args[1:], true
	}
	var addresses, texts []string
	for len(args) > 0 {
		if method, rest, ok := valueOption(args, "--request", "--method"); ok {
			deletes, args = strings.EqualFold(method, "DELETE"), rest
			continue
		}
		if _, rest, ok := valueOption(args, "-H", "--header", "-u", "--user", "-o", "--output", "-e", "--referer", "-x", "--proxy", "-A", "--user-agent", "-w", "--write-out", "-b", "--cookie"); ok {
			args = rest
			continue
		}
		arg := args[0]
		args = args[1:]
		if len(arg) > 1 && arg[0] == '-' && arg[1] != '-' {
			if _, method, ok := strings.Cut(arg, "X"); ok {
				if method == "" && len(args) > 0 {
					method, args = args[0], args[1:]
				}
				deletes = strings.EqualFold(method, "DELETE")
				continue
			}
		}
		if _, value, ok := strings.Cut(arg, "="); ok && strings.HasPrefix(arg, "--") {
			arg = value
		}
		if strings.HasPrefix(arg, "-") {
			continue
		}
		if spaced := strings.ContainsAny(arg, " \n{"); !spaced && (strings.Contains(arg, "://") || strings.HasPrefix(arg, string(elsewhere)) || bareHost.MatchString(arg) || here(arg)) {
			addresses = append(addresses, arg)
		} else if api && !spaced {
			addresses = append(addresses, "https://gitlab.com/"+strings.TrimPrefix(arg, "/"))
		} else {
			texts = append(texts, arg)
		}
	}
	d.asksToEnd(run, deletes, addresses, append(texts, input.text()))
}

var (
	codeAddress = regexp.MustCompile("(?i)[fr]?[\"'`]((?:https?://)[^\"'`\\s]+)[\"'`]")
	codeDelete  = regexp.MustCompile("(?i)\\.delete\\(\\s*[fr]?[\"'`](https?://[^\"'`\\s]+)")
	codeMethod  = regexp.MustCompile(`["']DELETE["']`)
	awsCall     = regexp.MustCompile(`\.((?:delete|terminate|purge)_[a-z_]+)\(([^)]*)`)
	quotedWord  = regexp.MustCompile(`["']([^"']+)["']`)
)

// codeAsks judges the requests that code typed into the command sends: an HTTP library's
// DELETE, a GraphQL mutation, or a call of the AWS library.
func (d *decider) codeAsks(run running, code string) {
	if !strings.Contains(strings.ToLower(code), "delete") && !strings.Contains(code, "boto3") {
		return
	}
	var gone, all []string
	for _, m := range codeDelete.FindAllStringSubmatch(code, -1) {
		gone = append(gone, m[1])
	}
	for _, m := range codeAddress.FindAllStringSubmatch(code, -1) {
		all = append(all, m[1])
	}
	for _, at := range codeMethod.FindAllStringIndex(code, -1) {
		near := code[max(0, at[0]-200):min(len(code), at[1]+200)]
		for _, m := range codeAddress.FindAllStringSubmatch(near, -1) {
			gone = append(gone, m[1])
		}
	}
	d.asksToEnd(run, len(gone) > 0, gone, nil)
	d.asksToEnd(run, false, all, []string{code})
	if strings.Contains(code, "boto3") {
		for _, m := range awsCall.FindAllStringSubmatch(code, -1) {
			l := line{words: []string{strings.ReplaceAll(m[1], "_", "-")}, behind: []bool{false}}
			for _, value := range quotedWord.FindAllStringSubmatch(m[2], -1) {
				l.words, l.behind = append(l.words, value[1]), append(l.behind, true)
			}
			d.service(run, "aws", l, strings.Fields(providers["aws"].spared))
		}
	}
}

// aroundGit refuses a forced push by a git that is not the one in front, which would ask the
// remote what the push takes: one that sudo or env -i starts, or that is named by its path.
func (d *decider) aroundGit(run running, sh *shell) {
	around := run.path || run.other || run.skip != "" && run.skip != sh.skipReason()
	if d.away || !around || !git.Forces(d.spelled(run)) {
		return
	}
	d.refuse(answer{Rule: "git", Fixed: true}, unwritten,
		"This forced push goes around the `git` that hov-guard puts first on PATH, which checks what a push would delete or overwrite.",
		"Run it as plain `git push`, without sudo, env -i or a path in front.")
}
