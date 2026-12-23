## Highlights

- hov-guard now refuses commands that delete cloud servers, databases, clusters and buckets for good, across about 40 tools from AWS to Vercel, typed or hidden in a script.

## Upgrade

Nothing to do. `./setup --update` rebuilds the check. If you added a cloud tool since the last update, that run also puts its link in the stand-ins' folder.

## Details

- New rows for `aws`, `gcloud`, `az`, `kubectl`, `helm`, `pulumi`, `doctl`, `fly`, `heroku`, `vercel`, `wrangler`, `redis-cli`, `mongosh` and others. The table is in `tools/hov-guard/README.md`.
- 16 of those tools are also checked when a Makefile or a script starts them.
- An agent can delete a server, disk or resource group it rented by naming it twice: `HOV_GUARD_REMOVE=job-1 gcloud compute instances delete job-1`. A cleanup script needs nothing extra.
- Deletes in a Kubernetes cluster or a storage endpoint on this machine go through, and so do dry runs. Dropping a local database is still refused, as before.
- Also refused now: copying an empty folder over a bucket or another machine with a delete option, `DROP DATABASE ... WITH (FORCE)`, `podman volume rm --all`, and removing a personal folder such as `~/Documents` or a service's data under `/var/lib`.
