## Highlights

- A confirmed Gemini outage now has its own failure reason, distinct from a partial review that might contain findings.

## Upgrade

No action. The round stays charged. A failure notice neither starts a fallback review nor clears a change for merge.

## Details

- Fresh and harvested runs record `failure_notice: true` for the two recognized outage messages after salvage confirms a provider notice. The ledger stores no message text. The same words in a reply, an unfamiliar notice or an empty turn alone do not qualify. A harvest also needs a progress record showing the original adapter returned no bytes; a run that ended before submitting records no observation. Older attempts without that observation remain unconfirmed.
- The landing script checks the attempt and revision before naming the failure. Conflicting delivery proofs do not start a reviewer. The lane report counts confirmed notices as known delivery losses on fresh runs.
