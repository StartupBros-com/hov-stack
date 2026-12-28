## Highlights

- A push that takes a server, database, bucket or DNS zone out of your Terraform files is now stopped before HCP Terraform or a pipeline applies it.
- A push that turns off a server's or database's delete protection in those files is stopped too.
- The refusal names what would go and shows how to let it through when you mean it.

## Details

- The switches are `prevent_destroy`, `delete_protection`, `deletion_protection` and others like them.
- A server can go without anyone typing a command that says so. Its block is commented out so that something else can be deployed first, the commit is pushed, and the pipeline applies it. `git push` is the last step your agent takes itself, so hov-guard now compares the `*.tf` and `*.tofu` files there with what is already published.
- Deploy one thing with `terraform apply -target`, move it with a `moved` block, let Terraform forget it with a `removed` block, or put `HOV_GUARD_REMOVE=module.web` in front of the push.
- We replayed 3,531 pushes from four public infrastructure repositories: 45 were stopped, and we opened every one. In 42 Terraform would have destroyed something that holds data, or its protection was turned off. Two had been moved by hand. One was wrong: a module that has `container` in its name and holds nothing.
- A push that changes no Terraform files takes about 20 ms longer. When the files cannot be read in ten seconds, the push goes ahead, and nothing is fetched for the check.
- Not seen: a change that makes Terraform replace the thing, such as another region (`terraform apply` of a saved plan is checked for that), an entry taken out of a `for_each` map, a folder deleted whole, `*.tf.json`, and other tools' files.
- Turn on your provider's own delete protection as well. It holds even when the change comes from somewhere else.
