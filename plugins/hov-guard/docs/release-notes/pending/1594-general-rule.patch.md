## Highlights

- An agent that deletes a project, a queue, a volume or another thing that holds data at a service hov-guard has no rule for is now stopped until it names the thing.
- The same goes for web requests that delete, GraphQL mutations, and delete calls in code typed into a command.
- We scored it next to three more guards and on DCG's own tests, and published what it still loses.

## Details

hov-guard knew the big cloud tools by name and let the others through. `nats stream rm ORDERS`, `linode-cli volumes delete 42`, `curl -X DELETE https://api.example.com/v1/projects/shop` and a GraphQL `volumeDelete(...)` are refused now. To go ahead, the agent puts the name in front: `HOV_GUARD_REMOVE=ORDERS nats stream rm ORDERS`. Single records, keys and objects still go through, and so do services on your own machine, test runners and package managers.

Also new:

- Code typed into a command for Python, Node, Ruby, Perl or PHP is read for the commands it hands to a shell.
- A forced push that goes around hov-guard's `git`, such as `sudo git push --force`, is refused.
- `gh secret delete`, `gh codespace delete --force`, and deletes in Vault, Databricks, restic, RabbitMQ and Kamal have rules of their own.
- Options in front, such as `podman --remote --url …` or `nerdctl -n prod`, no longer hide a deleted volume.

On 76 dangerous commands for hosted services, written by agents who knew no guard, 0.1.2 saved 20. The version we froze before reading them saved 50, and 0.1.3 saves 63. It stops 12 of the 80 ordinary ones, up from 9: mostly deletes that the provider can undo for some days.

Of the 706 commands in DCG's own tests that lose something for good, 0.1.3 saves 473, up from 337. DCG with its packs saves 676. [The comparison](https://github.com/StartupBros-com/hov-stack/blob/main/tools/hov-guard/compare/README.md) has every number and what hov-guard still loses.
