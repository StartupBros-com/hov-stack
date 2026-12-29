## Highlights

- A delete typed on a server is no longer taken for one on your own machine because its address says localhost.
- Deleting a data stream in Elasticsearch or OpenSearch is refused, like deleting an index.

## Details

hov-guard lets you delete what runs on your own machine: a local search index, a queue, a project in a local API. It knew such a service by its address, `localhost`. But in `ssh web 'curl -X DELETE localhost:9200/orders'` that address is the server's own, and the delete went through. It is refused now, and so is the same delete in a pod or a container on another machine, with `kafka-topics`, `nats`, `aws --endpoint-url`, `vault` or `mongorestore --drop`. Databases reached with `psql`, `mysql`, `redis-cli` or `mongosh` were already covered.

As with the same delete by the server's name, you let one through by naming it: `HOV_GUARD_REMOVE=orders`.

We asked the old and the new version about 19,080 commands that agents had really run, as text, without running them. None of the answers changed. Neither did any of 3,524 ordinary commands from the test sets.
