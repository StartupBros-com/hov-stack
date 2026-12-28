## Highlights

- A delete inside a container is refused when it would empty one of your own folders, a named volume, or a running database's data folder.
- Kubernetes: deleting by file is refused when the files name a whole namespace or a volume. The guard reads the files first.
- More whole databases are kept: a PostgreSQL cluster, all keys of a Redis server elsewhere, and a local Supabase stack stopped without its backup.
- On other machines it now knows more of the places that hold data, such as the backups folder and a database folder by its name.
- The line that turns the guard off now names the marketplace you installed it from.

## Details

We compared hov-guard with the test list of another guard, DCG, and sorted every command that only DCG stops. Most are things hov-guard lets through on purpose: one file, key or record, a service on your own machine, or old backups cleaned up by a rule. The rest took away a whole folder, volume or database, and those are what this version adds.

A folder you give a container with `-v` or `--mount` is judged like the same folder outside it. `docker run -v ~/Documents:/data alpine rm -rf /data` is refused, and clearing `node_modules` or `dist` in a mounted project is not.

Before the change went in, we asked the old and the new version about 19,080 commands that agents had really run, as text, without running them, and about 3,524 ordinary commands from the test sets. None of the ordinary ones is newly refused. Of the real ones ten are, and each deletes a whole database, local stack or channel.

On DCG's list of 706 commands that lose something for good, this version saves 486, up from 473. DCG with all its packs saves 676. [The comparison](https://github.com/StartupBros-com/hov-stack/blob/main/tools/hov-guard/compare/README.md) says what the rest are.

It also covers a set of secrets deleted at Doppler, CircleCI or Azure Pipelines, a mailing list with its members at Amazon SES, Mailchimp or Mailgun, a Discord channel or server, a Sentry project, and a bucket emptied from Python.
