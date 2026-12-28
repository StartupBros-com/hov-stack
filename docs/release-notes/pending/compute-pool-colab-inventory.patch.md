## Highlights

- If Colab drops the connection, compute-pool tries again to list your running machines.

## Details

An early TLS disconnect gets up to two more reads, never a second request to release a machine. If a rental list still cannot be read, `compute-pool sweep` reports the failure and exits 1 without saying that nothing has expired.
