## Highlights

- The rules announced with 0.1.20 are in this version. That release still carried the older programs, so please update.
- A delete inside a container is refused when it would empty one of your own folders, a named volume, or a running database's data folder.
- A delete typed on a server is no longer taken for one on your own machine because its address says localhost.
- Kubernetes: deleting by file is refused when the files name a whole namespace or a volume. The guard reads the files first.
- More whole databases are kept: a PostgreSQL cluster, all keys of a Redis server elsewhere, and a local Supabase stack stopped without its backup.
- Deleting a data stream in Elasticsearch or OpenSearch is refused, like deleting an index.

## Details

hov-guard's programs are built from one commit that the plugin names. For 0.1.20 we wrote the notes and left that commit where it was for 0.1.17, so its new rules were not in what you downloaded. This version names the right commit, and our checks now stop a release whose programs are older than the code in the repository.

A folder you give a container with `-v` or `--mount` is judged like the same folder outside it. `docker run -v ~/Documents:/data alpine rm -rf /data` is refused, and clearing `node_modules` or `dist` in a mounted project is not.

hov-guard lets you delete what runs on your own machine: a local search index, a queue, a project in a local API. It knew such a service by its address, `localhost`. But in `ssh web 'curl -X DELETE localhost:9200/orders'` that address is the server's own, and the delete went through. It is refused now, and so is the same delete in a pod or a container on another machine. Most of these you let through by naming what goes: `HOV_GUARD_REMOVE=orders`. A few have no such way past, such as emptying a whole Redis database or `mongorestore --drop`. WSL counts as your own machine here, because it shares `localhost` with Windows.

It also covers a set of secrets deleted at Doppler, CircleCI or Azure Pipelines, a mailing list with its members at Amazon SES, Mailchimp or Mailgun, a Discord channel or server, a Sentry project, and a bucket emptied from Python.

Before the changes went in, we asked the old and the new version about 19,080 commands that agents had really run, as text, without running them, and about 3,524 ordinary commands from the test sets. None of the ordinary ones is newly refused. Of the real ones ten are, and each deletes a whole database, local stack or channel.

On DCG's list of 706 commands that lose something for good, this version saves 487, up from 473. DCG with all its packs saves 676. [The comparison](https://github.com/StartupBros-com/hov-stack/blob/main/tools/hov-guard/compare/README.md) says what the rest are.
