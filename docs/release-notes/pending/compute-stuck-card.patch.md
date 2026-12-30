## Highlights

- A rented machine whose graphics card reads 100% with nothing running on it now counts as idle, so its set stops it.

## Details

On December 30, 2026 three of a machine's four RTX 5090 read 100% while no program ran and 2 MiB of their memory was in use. The set took that for work and would have kept the machine, at $1.87 an hour, until its last hour. A card that holds under 64 MiB is now read as doing nothing. `compute-pool ls` and the sweep also look inside a machine whose card is said to work while its processor rests, because vast repeats the same reading. A machine rented before this version keeps the old check: end it with `compute-pool down NAME`.
