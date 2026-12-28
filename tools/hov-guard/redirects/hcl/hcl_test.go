package hcl

import (
	"fmt"
	"strings"
	"testing"
)

const stack = `terraform {
  cloud {
    organization = "acme"
  }
}
`

// The configuration in most cases: a server in a module of this repository, and a bucket.
var start = map[string]string{
	"env/prod": stack + `
provider "hcloud" {}
module "web" {
  source = "../../modules/web"
  image  = "debian-12"
}
resource "aws_s3_bucket" "logs" { bucket = "acme-logs" }
resource "hcloud_firewall" "web" { name = "web" }
`,
	"modules/web": `
resource "hcloud_server" "this" {
  name      = "web-${var.stage}"
  user_data = <<-EOT
    #!/bin/sh
    echo "}"
  EOT
  lifecycle {
    prevent_destroy = true
  }
}
`,
}

func files(texts map[string]string) Files {
	f := Files{}
	for folder, text := range texts {
		f[folder] = Parse(text)
	}
	return f
}

func TestLosses(t *testing.T) {
	const module = `module "web" {
  source = "../../modules/web"
  image  = "debian-12"
}
`
	const image, gone = `  image  = "debian-12"`, "module.web[module.web.hcloud_server.this]"
	for _, c := range []struct{ name, folder, from, to, want string }{
		{"nothing", "env/prod", "", "", ""},
		{"another image", "env/prod", "debian-12", "debian-13", ""},
		{"a module commented out", "env/prod", module, "/*\n" + module + "*/\n", gone},
		{"line by line", "env/prod", module, "# " + strings.ReplaceAll(strings.TrimSpace(module), "\n", "\n# ") + "\n", gone},
		{"none of it", "env/prod", image, "  count = 0", gone},
		{"none for each", "env/prod", image, "  for_each = {}", gone},
		{"one for each", "env/prod", image, "  for_each = { a = 1 }", ""},
		{"a count worked out", "env/prod", image, "  count = var.on ? 1 : 0", ""},
		{"a count of something in it", "env/prod", image, "  scale = {\n    count = 0\n  }", ""},
		{"a bucket", "env/prod", `resource "aws_s3_bucket" "logs" { bucket = "acme-logs" }`, "", "aws_s3_bucket.logs"},
		{"what holds nothing", "env/prod", `resource "hcloud_firewall" "web" { name = "web" }`, "", ""},
		{"another name", "env/prod", `module "web"`, `module "site"`, gone},
		{"another name, said", "env/prod", module, "moved {\n  from = module.web\n  to = module.site\n}\n" + strings.Replace(module, `"web"`, `"site"`, 1), ""},
		{"one of many, moved", "env/prod", module, "moved {\n  from = module.web[\"a\"]\n  to = module.site\n}\n", ""},
		{"let go of", "env/prod", module, "removed {\n  from = module.web\n  lifecycle {\n    destroy = false\n  }\n}\n", ""},
		{"removed with what is there", "env/prod", module, "removed {\n  from = module.web\n  lifecycle {\n    destroy = true\n  }\n}\n", gone},
		{"a file cut short", "env/prod", `module "web" {`, "locals {\n  a = [ {\n" + `module "web" {`, ""},
		{"a brace too many", "env/prod", module, "}\n", ""},
		{"a module cut short", "modules/web", "prevent_destroy = true\n  }", "", ""},
		{"in the module", "modules/web", `resource "hcloud_server" "this"`, `resource "hcloud_firewall" "this"`, "module.web.hcloud_server.this"},
		{"moved in the module", "modules/web", `resource "hcloud_server" "this"`, "moved {\n from = hcloud_server.this\n to = hcloud_server.main\n}\n" + `resource "hcloud_server" "main"`, ""},
		{"the module from elsewhere now", "env/prod", `"../../modules/web"`, `"git::https://git.example/web.git"`, ""},
		{"the switch off", "modules/web", "prevent_destroy = true", "prevent_destroy = false", "module.web.hcloud_server.this-prevent_destroy"},
		{"the switch gone", "modules/web", "    prevent_destroy = true\n", "", "module.web.hcloud_server.this-prevent_destroy"},
		{"the switch in a variable", "modules/web", "prevent_destroy = true", "prevent_destroy = var.keep", ""},
	} {
		t.Run(c.name, func(t *testing.T) {
			after := map[string]string{}
			for folder, text := range start {
				after[folder] = text
			}
			if !strings.Contains(after[c.folder], c.from) {
				t.Fatalf("no %q in %s", c.from, c.folder)
			}
			after[c.folder] = strings.Replace(after[c.folder], c.from, c.to, 1)
			if c.want != "" {
				c.want = "env/prod: " + c.want
			}
			if got := said(Losses(files(start), files(after))); got != c.want {
				t.Errorf("got %q, want %q", got, c.want)
			}
		})
	}
}

func said(losses []Loss) string {
	var out []string
	for _, l := range losses {
		text := l.Folder + ": " + l.Name
		if l.Protection != "" {
			text += "-" + l.Protection
		} else if fmt.Sprint(l.Holds) != "["+l.Name+"]" {
			text += fmt.Sprint(l.Holds)
		}
		out = append(out, text)
	}
	return strings.Join(out, "; ")
}

// Terraform runs only in some folders, and only those are compared.
func TestWhereTerraformRuns(t *testing.T) {
	const gone = "gone"
	const bucket = `resource "aws_s3_bucket" "logs" {}` + "\n"
	const s3, aws = `terraform { backend "s3" {} }` + "\n", `provider "aws" { region = "eu-west-1" }` + "\n"
	for _, c := range []struct{ name, folder, before, after, want string }{
		{"a folder with its state", "infra", stack + bucket, stack, "infra: aws_s3_bucket.logs"},
		{"at the top", ".", stack + bucket, stack, ".: aws_s3_bucket.logs"},
		{"a backend", "infra", s3 + bucket, s3, "infra: aws_s3_bucket.logs"},
		{"a provider", "infra", aws + bucket, aws, "infra: aws_s3_bucket.logs"},
		{"a library of modules", "bucket", `terraform { required_version = ">= 1" }` + "\n" + bucket, `terraform {}`, ""},
		{"an example", "examples/full", stack + bucket, stack, ""},
		{"a folder that is gone", "infra", stack + bucket, gone, ""},
		{"all of it commented out", "infra", stack + bucket, "/*\n" + stack + bucket + "*/\n", "infra: aws_s3_bucket.logs"},
		{"nothing left but a comment", "infra", stack + bucket, "# nothing\n", "infra: aws_s3_bucket.logs"},
		{"a module from the registry", "infra", stack + `module "db" { source = "terraform-aws-modules/rds/aws" }`, stack, "infra: module.db"},
		{"one from another repository", "infra", stack + `module "main" { source = "git::https://git.example/terraform-aws-eks.git?ref=v1" }`, stack, "infra: module.main"},
		{"one that is in this repository now", "infra", stack + `module "db" { source = "git::https://git.example/s3.git" }`, stack + `module "db" { source = "../s3" }`, ""},
		{"one from another place", "infra", stack + `module "x" { source = "git::https://git.example/s3.git" }`, stack + `module "x" { source = "git::https://git.example/storage.git" }`, ""},
		{"one that holds nothing", "infra", stack + `module "main" { source = "terraform-aws-modules/iam/aws" }`, stack, ""},
		{"a part of one that holds nothing", "infra", stack + `module "main" { source = "terraform-aws-modules/s3-bucket/aws//modules/notification" }`, stack, ""},
		{"a module that calls itself", "infra", stack + bucket + `module "a" { source = "./" }`, stack + bucket, ""},
	} {
		t.Run(c.name, func(t *testing.T) {
			after := map[string]string{c.folder: c.after}
			if c.after == gone {
				after = nil
			}
			if got := said(Losses(files(map[string]string{c.folder: c.before}), files(after))); got != c.want {
				t.Errorf("got %q, want %q", got, c.want)
			}
		})
	}
}

// Text that is not Terraform, or stops half way, is read to its end and no further.
func TestParseAnything(t *testing.T) {
	for _, text := range []string{"", "{", "}", "}}{{", `"`, `"${`, "/*", "#", "<<", "<<EOF\nx", "resource \"a", "a {\n b {\n", "<<-EOT\n}\nEOT\n{", `resource "x_server" "y" { a = "${b["{"]}" }`, "\\", `"\`} {
		Losses(files(map[string]string{".": stack + text}), files(map[string]string{".": text}))
	}
	for _, text := range []string{`"${b["c"]} }"`, `"${replace("x}", "}", "")}"`, `"$${"`, `"%%{ {"`, `"${"${"}"}"}"`, `"${{ a = "}" }.a}"`, `"\"{"`, "<<E\n}\nE\n", "<<-E\n  ${\n  E\n", `"%{ if a }{%{ endif }"`} {
		got := Parse(`resource "x_server" "y" { a = ` + text + " }\nvariable z {}")
		if len(got) != 2 || got[0].Kind != "resource" || got[1].Kind != "variable" {
			t.Errorf("%s: a brace in a string was counted: %v", text, got)
		}
	}
	Parse(`a { b = ` + strings.Repeat(`"${`, 1<<20))
}

func FuzzParse(f *testing.F) {
	f.Add(start["env/prod"], start["modules/web"])
	f.Fuzz(func(_ *testing.T, a, b string) {
		Losses(files(map[string]string{".": stack + a, "m": b}), files(map[string]string{".": stack + b, "m": a}))
	})
}
