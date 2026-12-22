## Highlights

- Supabase reads through the bundled command now open a read-only transaction, so a query that calls a function which writes is refused. Queries that pass parameters still rely on the project's own setting.

## Details

`supabase-api sql` without `--write` already used Supabase's read-only database user. Older projects can lack the setting that also makes that user's transactions read-only, and there a query could still write to a few extension tables or through a `security definer` function. The command now opens each read with `set transaction read only`. Queries that pass `--param` go out as a single statement, so for those the project's own setting still decides. This stops accidental writes; SQL that deliberately ends the transaction first is not covered.
