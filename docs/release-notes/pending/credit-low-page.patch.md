## Highlights

- Get one message before your Azure credit runs out and your card is charged.

## Details

Add `"page_at": [0.2, 0.05]` to an Azure credit in the venue file. `compute-pool sweep --apply` then sends one message when 20% of the credit is left and another at 5%. It destroys nothing because of a low credit. Without the setting nothing changes.
