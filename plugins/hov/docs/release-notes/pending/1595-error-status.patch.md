## Highlights

- hov observe export now marks failed runs, checks, gateway requests and model calls as errors, so Langfuse and other trace viewers show you which task failed.

## Details

A failed span gets the OTel status ERROR (`code` 2) with a fixed message: `exit N` for `hov.run` or `hov.verify`, `http N` or `terminal error` for a gateway request or attempt, and `success=false` for a model call. The message comes only from stored fields, never from provider text. Langfuse maps this status to its ERROR level, so you can filter a project by level to find the trace whose independent check failed.

A cancelled request is not marked as an error, even when the router had already sent a 4xx or 5xx status. `hov observe failures` still lists its trace, as before. The journal does not store status, so an export you replay into it causes no conflict.
