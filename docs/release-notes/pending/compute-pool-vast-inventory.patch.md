## Highlights

- When Vast.ai limits requests, compute-pool waits longer for your rental list and for the final label check before each deletion.

## Details

The list and the final label check now get up to eight attempts instead of three. If either read still fails, `compute-pool sweep` reports the error and leaves the rentals it couldn't verify alone. Delete and label commands are unchanged.
