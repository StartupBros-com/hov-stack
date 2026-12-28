// Package hcl reads a Terraform configuration as text, for one question: does a change take
// something out of it that holds data? Terraform destroys what the configuration no longer
// names, at the next apply, whoever or whatever runs that.
package hcl

import (
	"path"
	"regexp"
	"slices"
	"strings"
)

// HoldsData matches the types of resources with data in them, told by how the name ends:
// hcloud_server, aws_db_instance, google_storage_bucket. hcloud_server_network is not one.
var HoldsData = regexp.MustCompile(`(^|_)(server|instance|droplet|machine|vm|qemu|lxc|volume|disk|drive|database|db|cluster|bucket|container|table|dataset|file_?system|share|snapshot|ami|backup|vault|project|repository|zone|namespace|resource_group|replication_group|user_pool|[a-z]*search_domain|(kms|crypto)_key|(storage|cosmosdb|organizations|cloudflare)_account)(_v[0-9]+)?$`)

var (
	// A module from a registry or another repository cannot be read here, so its name decides.
	services = regexp.MustCompile(`^(rds|rds_aurora|aurora|eks|aks|gke|kubernetes_engine|efs|dynamodb|elasticache|redis|redshift|postgresql|mysql|mssql|sql_db|cloud_sql|documentdb|docdb|opensearch|elasticsearch|s3|gcs|cloud_storage|project_factory)$`)
	provider = regexp.MustCompile(`^terraform_[a-z]+_`)

	// Switches that make Terraform or the provider refuse to delete a thing.
	protection = regexp.MustCompile(`(?m)\b(prevent_destroy|delete_protection|deletion_protection|deletion_protection_enabled|enable_deletion_protection|rebuild_protection|termination_protection|disable_api_termination)\s*=\s*([^\s}]+)`)

	source  = regexp.MustCompile(`(?m)^\s*source\s*=\s*"([^"]*)"`)
	from    = regexp.MustCompile(`(?m)^\s*from\s*=\s*(\S+)`)
	none    = regexp.MustCompile(`(?m)^\s*(count\s*=\s*0|for_each\s*=\s*(\{\s*\}|\[\s*\]|toset\(\[\s*\]\)))\s*$`)
	spared  = regexp.MustCompile(`\bdestroy\s*=\s*false\b`)
	backend = regexp.MustCompile(`\b(backend\s*"[^"]*"|cloud)\s*\{`)
	index   = regexp.MustCompile(`\[[^\]]*\]`)
	heredoc = regexp.MustCompile(`^<<-?[ \t]*([A-Za-z_][\w-]*)[^\n]*\n`)
	sample  = regexp.MustCompile(`(^|/)(examples?|tests?|fixtures?|testdata)(/|$)`)
)

// Block is a block at the top of a file: `resource "hcloud_server" "web" { ... }`.
type Block struct {
	Kind   string
	Labels []string
	body   string // comments out, strings without what is worked out in them
	own    string // the same less what is in the blocks and maps in it
}

// broken is the kind of a block that stands for a file whose braces do not match. Terraform
// reads nothing in a folder with such a file, and so destroys nothing.
const broken = "}"

var (
	Unread = Block{Kind: broken}     // stands for a file that cannot be had
	Run    = Block{Kind: "provider"} // marks a folder that Terraform is known to run in
)

// Files is a configuration: the blocks of each folder, by its path.
type Files map[string][]Block

// Loss is one thing a change takes away, and Holds what goes with it that holds data.
type Loss struct {
	Key
	Holds []string
}

// Key says what a loss is about. Protection is set when the thing stays and only the switches
// that keep it from being deleted go.
type Key struct{ Folder, Name, Protection string }

// plain is a text without its comments and heredocs, and with no brace or line break in a
// string, so that what is left nests as its braces say.
func plain(text string) string {
	var out strings.Builder
	for i := 0; i < len(text); {
		rest := text[i:]
		switch {
		case strings.HasPrefix(rest, "/*"):
			end := strings.Index(rest[2:], "*/")
			if end < 0 {
				return out.String()
			}
			i += end + 4
		case rest[0] == '#' || strings.HasPrefix(rest, "//"):
			end := strings.IndexByte(rest, '\n')
			if end < 0 {
				return out.String()
			}
			i += end
		case strings.HasPrefix(rest, "<<"):
			open := heredoc.FindStringSubmatch(rest)
			if open == nil {
				out.WriteByte('<')
				i++
				continue
			}
			out.WriteString(`""`)
			i += len(open[0])
			for i < len(text) {
				line, _, more := strings.Cut(text[i:], "\n")
				i += len(line)
				if strings.TrimSpace(line) == open[1] {
					break
				}
				if more {
					i++
				}
			}
		case rest[0] == '"':
			out.WriteByte('"')
			i = str(text, i+1, &out, 0)
			out.WriteByte('"')
		default:
			out.WriteByte(rest[0])
			i++
		}
	}
	return out.String()
}

// str reads the string that text has from i on, after its first quote, writes what it says
// itself to out (which may be nil) and returns where it ends.
func str(text string, i int, out *strings.Builder, depth int) int {
	for i < len(text) {
		rest := text[i:]
		switch {
		case rest[0] == '"':
			return i + 1
		case rest[0] == '\n':
			return i
		case rest[0] == '\\':
			i += 2
		case strings.HasPrefix(rest, "$${"), strings.HasPrefix(rest, "%%{"): // the text ${
			i += 3
		case strings.HasPrefix(rest, "${"), strings.HasPrefix(rest, "%{"):
			i = template(text, i+2, depth+1)
		default:
			if out != nil && rest[0] != '{' && rest[0] != '}' {
				out.WriteByte(rest[0])
			}
			i++
		}
	}
	return len(text)
}

// template returns where the ${...} ends whose inside starts at i.
func template(text string, i, depth int) int {
	if depth > 50 { // nobody writes that
		return len(text)
	}
	for open := 1; i < len(text); {
		switch text[i] {
		case '"':
			i = str(text, i+1, nil, depth)
			continue
		case '{':
			open++
		case '}':
			open--
		}
		if i++; open == 0 {
			return i
		}
	}
	return len(text)
}

// closing is where the block or map that opens at text[at] ends.
func closing(text string, at int) int {
	for depth := 0; at < len(text); at++ {
		switch text[at] {
		case '{':
			depth++
		case '}':
			if depth--; depth == 0 {
				return at
			}
		}
	}
	return len(text)
}

// Parse reads the blocks of one file, up to where its braces stop matching.
func Parse(text string) (blocks []Block) {
	text = plain(text)
	for start := 0; ; {
		head, _, more := strings.Cut(text[start:], "{")
		if strings.Contains(head, "}") {
			return append(blocks, Block{Kind: broken})
		}
		if !more {
			return blocks
		}
		open := start + len(head)
		end := closing(text, open)
		if end == len(text) {
			return append(blocks, Block{Kind: broken})
		}
		head = head[strings.LastIndexByte(head, '\n')+1:]
		if words := strings.Fields(head); len(words) > 0 {
			b := Block{Kind: words[0], body: text[open+1 : end]}
			for _, word := range words[1:] {
				b.Labels = append(b.Labels, strings.Trim(word, `"`))
			}
			var own strings.Builder
			for at := 0; at < len(b.body); at++ {
				own.WriteByte(b.body[at])
				if b.body[at] == '{' {
					last := closing(b.body, at)
					if strings.TrimSpace(b.body[at+1:last]) != "" {
						own.WriteString("...")
					}
					at = last - 1
				}
			}
			b.own = own.String()
			blocks = append(blocks, b)
		}
		start = end + 1
	}
}

// callee is the folder of a module that is in the same repository.
func (b Block) callee(folder string) (string, bool) {
	at := source.FindStringSubmatch(b.own)
	if b.Kind != "module" || at == nil || !strings.HasPrefix(at[1], ".") {
		return "", false
	}
	return path.Join(folder, at[1]), true
}

// elsewhere reports a module whose name, or whose source's, says that it holds data.
func (b Block) elsewhere() bool {
	names := []string{b.Labels[0]}
	if at := source.FindStringSubmatch(b.own); at != nil {
		name, _, _ := strings.Cut(at[1], "?")
		if part := strings.LastIndex(name, "//"); part > 0 && name[part-1] != ':' {
			name = name[part:]
		}
		names = append(names, strings.Split(strings.TrimSuffix(name, ".git"), "/")...)
	}
	return slices.ContainsFunc(names, func(name string) bool {
		name = provider.ReplaceAllString(strings.ReplaceAll(name, "-", "_"), "")
		return HoldsData.MatchString(name) || services.MatchString(name)
	})
}

// holding is what a configuration has: what holds data, by address, with the protections that
// are on; the modules it calls; and the addresses that are not gone when they are missing: it
// says that they are renamed or let go of, or they are in a module that cannot be read here.
type holding struct {
	data    map[string]map[string]bool
	modules map[string]bool
	kept    []string
	broken  bool
}

func (f Files) read(h *holding, folder, prefix string, outer map[string]bool, depth int) {
	if depth > 8 { // a module that calls itself
		return
	}
	for _, b := range f[folder] {
		on := map[string]bool{}
		for name := range outer {
			on[name] = true
		}
		for _, set := range protection.FindAllStringSubmatch(b.body, -1) {
			if set[2] != "false" { // a variable may well be true
				on[set[1]] = true
			}
		}
		switch {
		case b.Kind == broken:
			h.broken = true
		case b.Kind == "moved", b.Kind == "removed" && spared.MatchString(b.body):
			if at := from.FindStringSubmatch(b.own); at != nil {
				h.kept = append(h.kept, prefix+index.ReplaceAllString(at[1], ""))
			}
		case none.MatchString(b.own):
		case b.Kind == "resource" && len(b.Labels) == 2 && HoldsData.MatchString(b.Labels[0]):
			h.data[prefix+b.Labels[0]+"."+b.Labels[1]] = on
		case b.Kind == "module" && len(b.Labels) == 1:
			name := prefix + "module." + b.Labels[0]
			h.modules[name] = true
			if inside, ok := b.callee(folder); ok {
				f.read(h, inside, name+".", on, depth+1)
			} else {
				h.kept = append(h.kept, name)
				if b.elsewhere() {
					h.data[name] = on
				}
			}
		}
	}
}

func (f Files) holding(folder string) *holding {
	h := &holding{data: map[string]map[string]bool{}, modules: map[string]bool{}}
	f.read(h, folder, "", nil, 0)
	return h
}

// roots are the folders Terraform is run in: they say where the state is or which provider to
// use, and no other folder calls them as a module. An example or a test stands for nothing.
func (f Files) roots() (roots []string) {
	called := map[string]bool{}
	for folder, blocks := range f {
		for _, b := range blocks {
			if inside, ok := b.callee(folder); ok {
				called[inside] = true
			}
		}
	}
	for folder, blocks := range f {
		if !called[folder] && !sample.MatchString(folder) && slices.ContainsFunc(blocks, func(b Block) bool {
			return b.Kind == "provider" || b.Kind == "terraform" && backend.MatchString(b.body)
		}) {
			roots = append(roots, folder)
		}
	}
	slices.Sort(roots)
	return roots
}

// Within reports whether address is name, or something in the module of that name.
func Within(address, name string) bool {
	return address == name || strings.HasPrefix(address, name+".")
}

// Losses is what a configuration had before and has no longer: what holds data, and the
// protection of what stays. A folder without a file left is not among them: Terraform does
// not run there any more, or it moved, and nothing is destroyed by that. One whose files are
// all commented out is.
func Losses(before, after Files) (losses []Loss) {
	for _, folder := range before.roots() {
		if _, there := after[folder]; !there {
			continue
		}
		had, has := before.holding(folder), after.holding(folder)
		if has.broken {
			continue
		}
		inside := map[string]int{} // where a module's loss is in losses
		addresses := []string{}
		for address := range had.data {
			addresses = append(addresses, address)
		}
		slices.Sort(addresses)
		for _, address := range addresses {
			on, there := has.data[address]
			if there {
				off := []string{}
				for name := range had.data[address] {
					if !on[name] {
						off = append(off, name)
					}
				}
				if slices.Sort(off); len(off) > 0 {
					losses = append(losses, Loss{Key: Key{folder, address, strings.Join(off, ", ")}})
				}
				continue
			}
			if has.modules[address] || slices.ContainsFunc(has.kept, func(name string) bool { return Within(address, name) }) {
				continue
			}
			name := address
			for module := range had.modules { // the outermost one that went with it
				if !has.modules[module] && Within(address, module) && (name == address || Within(name, module)) {
					name = module
				}
			}
			if at, seen := inside[name]; seen {
				losses[at].Holds = append(losses[at].Holds, address)
				continue
			}
			inside[name] = len(losses)
			losses = append(losses, Loss{Key: Key{folder, name, ""}, Holds: []string{address}})
		}
	}
	return losses
}
