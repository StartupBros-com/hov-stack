## Highlights

- Your agent can no longer take the delete lock off a server or a database through AWS, Google Cloud or the Hetzner API. Turning a lock on still works.

## Details

- By `aws`: `--no-deletion-protection` for RDS, DocumentDB and Neptune, `--no-deletion-protection-enabled` for a DynamoDB table, and `disableApiTermination` for an EC2 server in its three spellings.
- By `gcloud`: `--no-deletion-protection` for a server or a Cloud SQL database, `--no-delete-protection` for Firestore.
- By `curl`: Hetzner's `change_protection` of a server, volume or image, also when the data comes from a variable, a heredoc or a pipe. Data that `curl` reads from a file is not seen.
- There is no override. If the lock really has to come off, run the command in a terminal of your own.
