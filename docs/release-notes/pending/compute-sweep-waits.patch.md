## Highlights

- The compute-pool sweep now waits when Vast.ai limits requests, instead of failing after five seconds.

## Details

Every chat on a machine shares one Vast.ai key. On December 29, 2026 one chat spent four minutes trying to reach seven machines that were still starting, and a scheduled sweep in the middle of that was refused the list of rentals. The sweep now asks for its list for up to five minutes, and for up to a minute in all for its checks before deletions, with uneven pauses. Between two deletions it lets a waiting `compute-pool label` go first. If Vast.ai still refuses, it reports `READ FAILED`, exits 1 and ends nothing it couldn't check. Other commands answer or fail as quickly as before.
