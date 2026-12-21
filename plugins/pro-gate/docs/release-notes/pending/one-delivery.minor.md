## Highlights

- Pro Gate now always sends Gemini your diff itself. The modes that asked ChatGPT to read your repository through its GitHub connector are gone.
- When reviews are paused, the message now says why, so you know whether to wait, solve a Google CAPTCHA or sign the review browser back in.

## Upgrade

No action for most installs. If a script of yours passes `--input both` or `--input connector`, remove it: Pro Gate now refuses both. `--input bundle` still works and changes nothing.

You can delete `PRO_GATE_INPUT_POLICY`, `PRO_REVIEW_INPUT` and `PRO_GATE_NOTHINK_SECS` from `~/.pro-review-daemon/.env`. They are ignored now.

## Details

- **One delivery:** every review attaches the reviewed diff. `--input` accepts only `bundle`; any other value exits `2` before anything is written, opened or sent. A setting left over from the old modes is ignored, not an error.
- **Old connector reviews:** a review that the connector delivered earlier can still be read with `--review-facts`. It never counts as the current review, so the next review of that commit sends the diff.
- **Watchdog:** the check that stopped a run when it saw no sign of thinking is removed. It read a line that only the retired ChatGPT driver printed. `PRO_GATE_STALL_SECS` still stops a silent run.
- **Messages:** the cooldown line now starts `Gemini account back-off cooldown active` and names a CAPTCHA or a signed-out browser when that is the cause. A send that opened no conversation now reads `the send produced no Gemini conversation`, and throttle lines say `Gemini throttle` where they said `ChatGPT throttle`. If you match any of these in a script, update the text. The ledger's `reason` values are unchanged.
