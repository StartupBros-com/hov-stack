## Highlights

- A delete typed on a server is no longer taken for one on your own machine because its address says localhost.
- Deleting a data stream in Elasticsearch or OpenSearch is refused, like deleting an index.

## Details

hov-guard lets you delete what runs on your own machine: a local search index, a queue, a project in a local API. It knew such a service by its address, `localhost`. But in `ssh web 'curl -X DELETE localhost:9200/orders'` that address is the server's own, and the delete went through. It is refused now, and so is the same delete in a pod or a container on another machine, with `kafka-topics`, `nats`, `aws --endpoint-url`, `vault`, `redis-cli`, `mongosh` or `mongorestore --drop`.

Most of these you let through by naming what goes, as with the same delete by the server's name: `HOV_GUARD_REMOVE=orders`. A few have no such way past, such as emptying a whole Redis database or `mongorestore --drop`.

WSL counts as your own machine here, because it shares `localhost` with Windows. `wsl dropdb shop_test` and `wsl redis-cli FLUSHDB` are no longer refused.

We asked the old and the new version about 19,080 commands that agents had really run, as text, without running them. None of the answers changed. Neither did any of 3,524 ordinary commands from the test sets.
