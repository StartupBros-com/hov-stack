## Highlights

- hov-guard reads the saved Terraform plan before an apply and refuses one that would delete or replace a server or a database. With no plan to read, it says how to save one.
- hov-guard now checks the commands agy runs once you switch it on, and you can add it to Codex's hook file.
- In omp, an rm typed in the shell tool now goes through hov-guard's check. Before, only removals inside scripts did.
- hov-guard refuses a curl call that deletes a Hetzner server, volume or image, or rebuilds a server.
