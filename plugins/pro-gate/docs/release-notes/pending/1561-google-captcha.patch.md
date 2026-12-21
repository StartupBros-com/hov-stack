## Highlights

- When Google shows its unusual traffic CAPTCHA, pro-gate now stops within seconds and asks you to solve it, instead of waiting over a minute and saying Gemini is down.

## Upgrade

No action. When a run reports the CAPTCHA, open the review browser, load gemini.google.com and solve it. Nothing was sent and the round is given back.

## Details

- The Gemini driver recognizes a redirect to `google.com/sorry/` on the usage page and on the composer page. It exits `7`, the code it already used for a signed-out browser, records `unusual-traffic` in the session record and `gemini-unusual-traffic` in the cooldown file, and loads no further page. The review run exits `8`, as it does for a signed-out browser.
- A check meant to pause a retry during an account cooldown compared against words the cooldown message never contained, so it never ran. It is removed rather than repaired. A retry starts only after the engine has proved that nothing was sent, and the run already refunds the round in that case, after its normal final scan. The pause would have made that wait longer and then kept the charge.
