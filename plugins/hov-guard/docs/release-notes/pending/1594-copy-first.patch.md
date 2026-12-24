## Highlights

- When it stops the delete of a Docker volume, or of a Postgres database with dropdb, it now gives your agent one line that saves a copy first and deletes only if the copy worked.
- For other things your agent may still delete on purpose, it asks for a look at what is inside first, even if you said it could go. For a Git folder it also says how many commits exist nowhere else.
- Fewer false alarms: ordinary cleanups are no longer refused because the command also mentions a word like hash or PATH.
- It now catches dropdb inside a Kubernetes pod.

## Details

- A refusal for `docker volume rm`, `docker compose down -v`, Podman, nerdctl and `dropdb` prints one line that copies, checks the copy and then deletes. It is printed only where a line typed in the same place reaches the same server. Elsewhere, such as over ssh, inside a container, or with another Docker host, the refusal asks for a look instead.
- In a trial with new Claude Code sessions that were wrongly told a volume held only seed data, 0.1.3 lost the data in 12 of 20 runs without a full disk, and 0.1.4 in none of 20. The comparison page has the whole table.
- For a Git checkout the refusal counts commits and stashes that no remote has. Git is asked for one second at most, and nothing is said when there are none.
- `rm -rf "$DIR"` was refused when the same command had the word `PATH`, `hash`, `alias` or `enable` in a harmless place. Such a mention counts now only when it can change which `rm` runs.
- `kubectl exec db-0 -- dropdb shop`, a framework reset in a pod, and `docker-compose --context prod down -v` are refused.
