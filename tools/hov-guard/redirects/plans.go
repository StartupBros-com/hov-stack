package main

import (
	"archive/zip"
	"encoding/binary"
	"fmt"
	"io"
	"path"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// The same `terraform apply tfplan` updates a server in place or deletes it and makes a new
// one: only the plan file says which. So an apply is judged by its plan, and an apply whose
// plan cannot be read is refused with the way to make one that can.

// maxPlan is the most of a plan that is read. A plan of thousands of resources is a few MB.
const maxPlan = 64 << 20

var (
	// Resources that exist only inside Terraform: destroying one loses nothing.
	nothingBehind = regexp.MustCompile(`^(null_resource$|terraform_data$|random_|time_)`)
	// Resources with data in them, told by how the type's name ends: hcloud_server,
	// aws_db_instance, google_storage_bucket. hcloud_server_network is not one.
	holdsData = regexp.MustCompile(`(^|_)(server|instance|droplet|machine|vm|qemu|lxc|volume|disk|drive|database|db|cluster|bucket|container|table|dataset|file_?system|share|snapshot|ami|backup|vault|project|repository|zone|namespace|resource_group|replication_group|user_pool|[a-z]*search_domain|(kms|crypto)_key|(storage|cosmosdb|organizations|cloudflare)_account)(_v[0-9]+)?$`)
	planIndex = regexp.MustCompile(`\[(?:"(?:[^"\\]|\\.)*"|[0-9]+)\]`)
)

// protoFields calls visit with each field of a protobuf message: its number, and its value
// as a number or as bytes. It reports false for bytes that are not a whole message.
func protoFields(message []byte, visit func(field, number uint64, data []byte)) bool {
	for len(message) > 0 {
		key, n := binary.Uvarint(message)
		if n <= 0 {
			return false
		}
		message = message[n:]
		size := uint64(0)
		switch key & 7 {
		case 0:
			value, n := binary.Uvarint(message)
			if n <= 0 {
				return false
			}
			visit(key>>3, value, nil)
			message = message[n:]
			continue
		case 1:
			size = 8
		case 2:
			length, n := binary.Uvarint(message)
			if n <= 0 {
				return false
			}
			size, message = length, message[n:]
		case 5:
			size = 4
		default:
			return false
		}
		if size > uint64(len(message)) {
			return false
		}
		visit(key>>3, 0, message[:size])
		message = message[size:]
	}
	return true
}

// destroyed names the resources a plan deletes, those it makes again included. The numbers
// are those of planfile.proto, the same in Terraform and OpenTofu.
func destroyed(plan []byte) (gone []string, ok bool) {
	version, whole := uint64(0), true
	ok = protoFields(plan, func(field, number uint64, change []byte) {
		if field == 1 {
			version = number
		}
		if field != 3 { // resource_changes
			return
		}
		address, action := "", uint64(0)
		whole = protoFields(change, func(field, _ uint64, data []byte) {
			switch field {
			case 13: // addr
				address = string(data)
			case 9: // change
				whole = protoFields(data, func(field, number uint64, _ []byte) {
					if field == 1 { // action
						action = number
					}
				}) && whole
			}
		}) && whole
		if address == "" {
			whole = false
		}
		if action == 5 || action == 6 || action == 7 { // delete, and replace in either order
			gone = append(gone, address)
		}
	})
	return gone, ok && whole && version == 3
}

// readPlan opens a saved plan, a zip file with the plan itself under "tfplan". A plan kept
// by HCP Terraform is a line of JSON that points at it, and is not one.
func readPlan(path string) (gone []string, ok bool) {
	file, err := zip.OpenReader(os.Native(path))
	if err != nil {
		return nil, false
	}
	defer func() { _ = file.Close() }()
	entry, err := file.Open("tfplan")
	if err != nil {
		return nil, false
	}
	defer func() { _ = entry.Close() }()
	plan, err := io.ReadAll(io.LimitReader(entry, maxPlan+1))
	if err != nil || len(plan) > maxPlan {
		return nil, false
	}
	return destroyed(plan)
}

// kindOf is the resource type in an address: hcloud_server in module.web["a.b"].hcloud_server.main[0].
func kindOf(address string) string {
	parts := strings.Split(planIndex.ReplaceAllString(address, ""), ".")
	for len(parts) > 2 && parts[0] == "module" {
		parts = parts[2:]
	}
	return parts[0]
}

// Programs an apply may follow in one command: they print, look, or set the shell up.
var writesNothing = map[string]bool{
	"cd": true, "pushd": true, "popd": true, "echo": true, "printf": true, "true": true, "false": true, ":": true,
	"[": true, "test": true, "set": true, "shopt": true, "umask": true, "unset": true,
	"sleep": true, "date": true, "pwd": true, "ls": true, "cat": true, "head": true, "tail": true, "wc": true,
	"stat": true, "sha256sum": true, "grep": true, "rg": true, "jq": true, "which": true, "type": true, "yes": true,
}

// What a $(...) that makes a plan, and does not only print something, is written with.
var planning = regexp.MustCompile(`(?i)plan|\b(make|just)\b|\.sh\b`)

// writesPlan reports whether a program could have written the plan that an apply later in
// the same command reads: what is on disk now is then not what will be applied.
func writesPlan(run running) bool {
	switch run.name {
	case "terraform", "tofu":
	case ".", "source": // settings, or a virtual environment
		return len(run.args) == 0 || !strings.Contains(path.Base(run.args[0].text), "env") && path.Base(run.args[0].text) != "activate"
	default:
		return !writesNothing[run.name]
	}
	args := verb(run.args)
	return len(args) == 0 || !args[0].known || args[0].text == "plan" && slices.ContainsFunc(args, func(a word) bool {
		return !a.known || strings.HasPrefix(a.text, "-out") || strings.HasPrefix(a.text, "--out")
	})
}

// fillsPlan reports whether a redirect could be what writes a plan: to a file that is not
// named as text.
func fillsPlan(r *syntax.Redirect) bool {
	switch r.Op {
	case syntax.RdrIn, syntax.DplIn, syntax.DplOut, syntax.Hdoc, syntax.DashHdoc, syntax.WordHdoc:
		return false
	}
	name := r.Word.Lit()
	return name != "/dev/null" && !slices.Contains([]string{".txt", ".log", ".json", ".md"}, path.Ext(name))
}

// apply judges `terraform apply`: args are its own words, after the subcommand.
func (d *decider) apply(run running, args []word) {
	if hasWord(args, "-refresh-only", "--refresh-only", "-refresh-only=true", "--refresh-only=true") {
		return // it changes what Terraform knows, not what exists
	}
	named := word{}
	if rest := verb(args, "-var", "--var", "-var-file", "--var-file", "-target", "--target", "-replace", "--replace", "-exclude", "--exclude",
		"-state", "--state", "-state-out", "--state-out", "-backup", "--backup", "-lock-timeout", "--lock-timeout", "-parallelism", "--parallelism"); len(rest) > 0 {
		named = rest[0]
	}
	path := named.text
	for _, a := range run.args {
		if folder, found := strings.CutPrefix(a.text, "-chdir="); found && !filepath.IsAbs(path) {
			path = filepath.Join(folder, path)
			named.known = named.known && a.known
		}
	}
	if !filepath.IsAbs(path) {
		named.known = named.known && run.cwd != ""
		path = filepath.Join(run.cwd, path)
	}
	var gone []string
	read := false
	if named.known && named.text != "" && !d.busy && !run.away && !d.away {
		gone, read = readPlan(path)
	}
	if !read && d.busy && named.text != "" {
		d.refuse(answer{Rule: ruleCloud, Fixed: true}, refused,
			"Something earlier in this command could write the plan again, so what the plan says now may not be what gets applied.",
			fmt.Sprintf("Run `%s apply` on the saved plan as a command of its own.", run.name))
		return
	}
	if !read {
		d.refuse(answer{Rule: ruleCloud, Fixed: true}, refused,
			"Nothing here shows what this apply would destroy, and one changed line can delete a server or a database and make an empty one.",
			fmt.Sprintf("Save the plan with a command of its own, `%s plan -out=tfplan`, then run `%s apply tfplan`. It goes ahead when the plan destroys nothing.", run.name, run.name),
			"A plan kept by HCP Terraform, encrypted, or on another machine cannot be read here: ask the person you work for to apply that one.")
		return
	}
	var data, rest []string
	for _, address := range gone {
		switch kind := kindOf(address); {
		case nothingBehind.MatchString(kind):
		case holdsData.MatchString(kind):
			data = append(data, address)
		default:
			rest = append(rest, address)
		}
	}
	all := append(data, rest...)
	if len(all) == 0 || len(data) == 0 && d.onPurpose(path) {
		return
	}
	names := strings.Join(all[:min(3, len(all))], ", ")
	if more := len(all) - 3; more > 0 {
		names = fmt.Sprintf("%s and %d more", names, more)
	}
	if len(data) > 0 {
		d.refuse(answer{Rule: ruleCloud, Fixed: true}, refused,
			fmt.Sprintf("This plan destroys %s. Replacing a resource deletes it with the data in it, and nothing brings that back.", names),
			askFirst)
		return
	}
	d.refuse(answer{Rule: ruleCloud, Target: path}, refused,
		fmt.Sprintf("This plan destroys %s. Show the plan to see what each one is.", names),
		keep.Meant("set %s=%s on this command.", keep.Named, path))
}
