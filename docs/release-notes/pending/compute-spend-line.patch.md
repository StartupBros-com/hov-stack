## Highlights

- A chat that has rented machines for more than $20 in a day is asked to make its program faster before it rents more.

## Details

`compute-pool stamp --venue`, and `up` or `each` for a new set (not with `--json`), print one line on stderr with what the chat's vast.ai rentals cost in the last 24 hours. The sum comes from what `sweep --tell-idle` writes down, so it appears only where that timer runs. The label on stdout is unchanged. `stamp` leaves the line out when both streams go into one pipe, where it would end up in the label.
