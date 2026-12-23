## Highlights

- hov-guard now checks the commands agy runs, once it is switched on, and can be added to Codex's hook file. In both, and in omp, it looks for its `rm` wrapper on the `PATH` those programs hand their commands, so a plain `rm -rf "$DIR"` the wrapper will judge is no longer refused.
- In omp, an `rm` typed in the shell tool now reaches hov-guard's `rm` wrapper. omp's shell has an `rm` of its own that it used instead, so the wrapper only saw removals inside scripts.
- hov-guard reads the saved plan before `terraform apply` or `tofu apply`, and refuses one that deletes or replaces a server, a database or anything else that exists outside Terraform. With no plan it can read, it refuses and says how to save one.
- hov-guard refuses a `curl` that deletes a Hetzner server, volume or image, or rebuilds a server, as it already did for `hcloud`.
