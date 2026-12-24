## Highlights

- In bypass mode, a Discord, Resend, WhatsApp or risky docker command that also writes a file is now refused with the reason. Claude Code would have run it without asking.
- Edits to Claude Code's settings files ask for your approval again in bypass mode.

## Details

Claude Code 2.1.354 and later skips a hook's approval question in bypass mode when the tool call writes a file. The refusal names the part that writes, such as `> out.json`; run the send again as its own command and you are asked as before. The settings files are now covered by three native `ask` rules, which hold in bypass mode. They match any file named `settings.json`, `settings.local.json` or `managed-settings.json`, as the guard always has.
