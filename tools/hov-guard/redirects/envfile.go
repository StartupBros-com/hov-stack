package main

import (
	"net/netip"
	"regexp"
	"slices"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// Most projects keep the address of their database in a file such as .env.production, and the
// code or the framework loads it: load_dotenv(".env.staging"), npx prisma migrate reset. The
// command says nothing about the server then, so the file is read. This is done only where it is
// certain which file and which variable count: a guess would stop work on somebody's own machine.

var (
	envName = regexp.MustCompile(`^(?:[^\s"'$]*/)?(\.env(?:\.[\w-]+)*|[\w-]+\.env)$`)
	envMade = regexp.MustCompile(`\.(?:example|sample|template|dist)$`) // to be filled in
	envLine = regexp.MustCompile(`(?m)^[ \t]*(?:export[ \t]+)?([A-Za-z_]\w*)[ \t]*=[ \t]*(?:"([^"\n]*)"|'([^'\n]*)'|([^\s"']*))`)
	// Code that loads the .env without giving its name.
	loadsEnv = regexp.MustCompile(`\bload_dotenv\(\s*(?:\)|override\b|verbose\b|find_dotenv\(\s*\))|\bdotenv/config\b|\bdotenv["']\)\.config\(\s*\)|\bdotenv\.config\(\s*\)|\bDotenv\.load!?\s*(?:$|[\n;])|\bloadEnvFile\(\s*\)|\bdotenv/load\b`)
	// The variables that say where a database is.
	envHost = regexp.MustCompile(`^(?:PGHOST(?:ADDR)?|(?:\w+_)?(?:DATABASE|DB|POSTGRES|POSTGRESQL|PG|MYSQL|MARIADB)_HOST(?:NAME)?)$`)
	envURL  = regexp.MustCompile(`^(?:\w+_)?(?:DATABASE|DB|POSTGRES|POSTGRESQL|PG|MYSQL|MARIADB|MONGO|MONGODB|DIRECT)(?:_\w+)?_(?:URL|URI|DSN)$|^DATABASE_?(?:URL|URI|DSN)$`)
	anyName = regexp.MustCompile(`[A-Za-z_]\w*`)
	// A variable that code asks the environment for.
	looksUp = regexp.MustCompile(`(?:environ(?:\.get)?|getenv|process\.env|ENV(?:\.fetch)?)\s*[\[(.]\s*["']?(\w+)`)
	libpq   = regexp.MustCompile(`(?i)psycopg|asyncpg|\bpg\b|\bpgsql:`)
	// A file that the command itself loads, for all it starts.
	chosenEnv = regexp.MustCompile(`(?:--env-file(?:-if-exists)?[= ]|\bdotenvx?\b[^\n;|&]*?\s-[ef][= ]?|(?:^|[\s;&|(])(?:\.|source)\s+)["']?([^\s"';&|)]+)`)
	// A database that the command names or sets itself, which goes before any file.
	setsOther = regexp.MustCompile(`(?i)\b\w*(?:DATABASE|DB|POSTGRES|PG|MYSQL|MARIADB)\w*=|\s--(?:url|database|connection)\b`)
	// Another choice of an environment in it, and what can make one.
	choosesOther = regexp.MustCompile(`(?i)\b(?:DJANGO_SETTINGS_MODULE|\w+_ENV|ENVIRONMENT)=|\s--(?:settings|config|schema|env|environment)\b|\bdotenv|(?:^|[\s;&|(])(?:\.|source)\s`)
)

// setsUp is a script that a command loads for its programs only.
var setsUp = regexp.MustCompile(`(?:^|[\s;&|(])(?:\.|source)\s+[^\s;&|]*(?:/activate|/nvm\.sh)(?:\s|;|&|$)`)

// envPlace is what an environment file says of where a database is.
type envPlace struct {
	near, far bool
	from      string // DATABASE_URL in .env.staging
}

// envChosen gives the files that a command loads by name, and whether it leaves the choice open.
func envChosen(typed string) (names []string, open bool) {
	if setsOther.MatchString(typed) {
		return nil, false
	}
	typed = setsUp.ReplaceAllString(typed, " ")
	for _, m := range chosenEnv.FindAllStringSubmatch(typed, -1) {
		if envName.MatchString(m[1]) {
			names = append(names, m[1])
		}
	}
	return names, len(names) == 0 && !choosesOther.MatchString(typed)
}

// envNamed gives the environment files that code opens by name, and says whether it loads the
// usual one without a name. A name that is put together can be any, and then there are none.
func envNamed(code string, hash bool) (names []string, bare bool) {
	code = quiet(code, hash, true)
	for i := 0; i < len(code); {
		end := skipped(code, i, hash)
		if end == i {
			i++
			continue
		}
		body, _ := bareText(code[i:end])
		if named := envName.MatchString(body); named && !envMade.MatchString(body) {
			names = append(names, body)
		} else if !named && len(body) < 200 && strings.Contains(body, ".env") && strings.ContainsAny(body, "${%") {
			return nil, false
		}
		i = end
	}
	return names, loadsEnv.MatchString(code)
}

// codeEnv tells where the database is that code finds in the environment files it loads. in is
// the folder of the code, and connects all of its text that can use what is in them.
func (d *decider) codeEnv(cwd, in, typed, connects string, hash, python bool) (is envPlace) {
	names, open := envChosen(typed)
	if len(names) > 0 {
		return d.envPlaces([]string{cwd}, names, connects)
	}
	if !open {
		return is
	}
	at := filepath.Join(cwd, in)
	if filepath.IsAbs(in) {
		at = in
	}
	var above []string // the folder of the code, and those above it in the same project
	home, _ := os.UserHomeDir()
	for dir := at; filepath.IsAbs(dir) && dir != home && len(above) < 5; dir = filepath.Dir(dir) {
		above = append(above, dir)
		if _, err := os.Lstat(filepath.Join(dir, ".git")); err == nil || dir == filepath.Dir(dir) {
			break
		}
	}
	names, bare := envNamed(connects, hash)
	add := func(more envPlace) {
		is.near, is.far = is.near || more.near, is.far || more.far
		if is.from == "" {
			is.from = more.from
		}
	}
	if len(names) > 0 { // which may be meant from the folder of the code, or from where it runs
		add(d.envPlaces([]string{cwd}, names, connects))
		add(d.envPlaces(above, names, connects))
	}
	switch {
	case bare && python: // load_dotenv() looks beside the code, and then upwards
		add(d.envPlaces(above, []string{".env"}, connects))
	case bare:
		add(d.envPlaces([]string{cwd}, []string{".env"}, connects))
	}
	return is
}

// frameworkEnv does so for a framework that loads .env by itself, as its own source says. Of
// the others only a file counts that the command loads.
func (d *decider) frameworkEnv(cwd, program, typed string) envPlace {
	settings, uses := "", "DATABASE_URL"
	read := func(names ...string) (found string) {
		for _, name := range names {
			for _, text := range d.fileTexts(cwd, name) {
				return text
			}
		}
		return ""
	}
	switch program {
	case "artisan":
		uses = "DB_CONNECTION DB_URL DATABASE_URL DB_HOST"
	case "prisma":
		settings = read("prisma.config.ts", "prisma.config.js", "prisma.config.mts", "prisma.config.mjs", ".config/prisma.ts")
		uses = settings + read("prisma/schema.prisma", "schema.prisma")
	case "drizzle-kit":
		settings = read("drizzle.config.ts", "drizzle.config.js", "drizzle.config.mts", "drizzle.config.mjs")
		uses = settings
	}
	if m := urlSetting.FindStringSubmatch(uses); m != nil { // and not the one for tests, or for a shadow
		uses = m[1]
	} else if urlWritten.MatchString(uses) { // url = "file:./dev.db"
		return envPlace{}
	} else if program == "prisma" {
		uses = "DATABASE_URL"
	}
	names, open := envChosen(typed)
	switch {
	case len(names) > 0:
		return d.envPlaces([]string{cwd}, names, uses)
	case !open:
		return envPlace{}
	case program == "artisan" || program == "drizzle-kit" && settings != "":
		return d.envPlaces([]string{cwd}, []string{".env"}, uses)
	case program == "prisma" && settings != "": // which has to load one itself
		names, bare := envNamed(settings, false)
		if bare {
			names = append(names, ".env")
		}
		return d.envPlaces([]string{cwd}, names, uses)
	case program == "prisma":
		return d.envPlaces([]string{cwd}, []string{"prisma/.env", ".env"}, uses)
	}
	return envPlace{}
}

var urlWritten = regexp.MustCompile(`\burl\s*[=:]\s*["'` + "`" + `]`)

var urlSetting = regexp.MustCompile(`\burl\s*[=:]\s*(?:env\(\s*["']|process\.env\.)(\w+)`)

// envPlaces looks for each file in the folders, first come first served, and reads the variables
// in it that uses has the name of. When uses has the name of another one that says where a
// database is, and no file sets it, nobody can say which one counts.
func (d *decider) envPlaces(folders, names []string, uses string) (is envPlace) {
	used := map[string]bool{}
	for _, name := range anyName.FindAllString(uses, -1) {
		used[name] = true
	}
	set := map[string]bool{}
	for _, name := range names {
		var texts []string
		for _, folder := range folders {
			if texts = d.fileTexts(folder, name); len(texts) == 0 && (strings.HasPrefix(name, "..") || filepath.IsAbs(name)) {
				texts = d.fileTexts(folder, filepath.Base(name)) // join(__dirname, "../.env"), BASE + "/.env"
			}
			if len(texts) > 0 {
				break
			}
		}
		for _, text := range texts {
			values := map[string]string{}
			for _, m := range envLine.FindAllStringSubmatch(strings.TrimPrefix(text, "\ufeff"), -1) {
				value := m[2] + m[3] + m[4]
				if now := os.Getenv(m[1]); now != "" {
					value = now // what is set already stays as it is
				}
				if used[m[1]] || strings.HasPrefix(m[1], "PGHOST") && libpq.MatchString(uses) {
					values[m[1]], set[m[1]] = value, true
				}
			}
			if kind := values["DB_CONNECTION"]; used["DB_CONNECTION"] && !slices.Contains([]string{"mysql", "mariadb", "pgsql", "sqlsrv"}, kind) {
				continue // Laravel's own word for it: with sqlite the host is a leftover
			}
			for variable, value := range values {
				var near, far bool
				switch {
				case envURL.MatchString(variable):
					near, far = addressAt(value)
				case envHost.MatchString(variable):
					near, far = hostAt(value)
				}
				if near = near && !strings.HasPrefix(variable, "PGHOST"); far && (is.from == "" || variable+" in "+name < is.from) {
					is.from = variable + " in " + name
				}
				is.near, is.far = is.near || near, is.far || far
			}
		}
	}
	for _, m := range looksUp.FindAllStringSubmatch(uses, -1) {
		if (envURL.MatchString(m[1]) || envHost.MatchString(m[1])) && !set[m[1]] {
			return envPlace{}
		}
	}
	return is
}

// addressAt tells where the database of an address is: neither when it does not say.
func addressAt(address string) (near, far bool) {
	scheme, rest, ok := strings.Cut(address, "://")
	if scheme = strings.ToLower(scheme); !ok || strings.HasPrefix(scheme, "sqlite") || scheme == "file" {
		return address != "" && !strings.Contains(scheme, "$"), false // a file: file:./dev.db
	}
	host := rest[strings.LastIndex(rest, "@")+1:] // a password can have any sign in it
	if end := strings.IndexAny(host, "/?#"); end >= 0 {
		host = host[:end]
	}
	if host == "" {
		for _, m := range addressPart.FindAllStringSubmatch(rest, -1) {
			host = m[2]
		}
		if host == "" {
			return true, false
		}
	}
	if !strings.HasSuffix(host, "]") {
		host = portOf.ReplaceAllString(host, "")
	}
	return hostAt(strings.Trim(host, "[]"))
}

var homeName = regexp.MustCompile(`(?i)\.(?:localhost|local|test|internal|lan|home|localdomain|invalid)\.?$`)

// hostAt tells whether a server is on this machine or its network, or out on the internet.
func hostAt(hosts string) (near, far bool) {
	for _, host := range strings.Split(hosts, ",") {
		if host = strings.TrimSpace(host); strings.Count(host, ":") < 2 || strings.Contains(host, "$") { // else it is an IPv6 address
			host = portOf.ReplaceAllString(host, "")
		}
		if host == "" {
			continue
		}
		if strings.Contains(host, "$") {
			host = inVariable.ReplaceAllString(host, "")
			if !strings.Contains(host, ".") {
				return false, false
			}
		}
		at, err := netip.ParseAddr(host)
		switch {
		case err == nil && (at.IsPrivate() || at.IsLoopback() || at.IsLinkLocalUnicast() || at.IsUnspecified()),
			err != nil && (nearby(host) || !strings.Contains(host, ".") || homeName.MatchString(host)): // db: a container
			near = true
		default:
			far = true
		}
	}
	return near, far && !near
}
