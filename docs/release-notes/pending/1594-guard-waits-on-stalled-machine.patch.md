## Highlights

- On a machine too busy to answer, hov-guard's check of a shell command gets 9 seconds instead of 5 before the command is refused.

## Details

A check normally takes about 0.1 seconds. Two harmless commands were refused on a machine under heavy load because theirs did not finish in time. The checker's own limit, 3 seconds, goes to 8 with hov-guard 0.1.32. A check that never answers still gets the command refused.
