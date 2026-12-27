## Highlights

- A scorer that gets a known answer wrong can no longer score anything. List a few answers it must get right, and scoring stops until it does.

## Details

`record.py try` in the `agent-swarm` skill reads an optional `cases.jsonl` beside the tries. Each line names a file with the exact score it must get, or says it must be refused. The record runs each one once per scorer and machine, and a round checks them before it starts any worker. Records without the file score as before. A record's own older copy of the script, which would pass over the file, is replaced the first time this version meets both.

Two ways to record a wrong score are closed. A scorer that printed progress lines and then a verdict over several lines had its last progress line read as the verdict. A scorer that printed `"valid": "false"`, with quotes, had the candidate counted as valid.
