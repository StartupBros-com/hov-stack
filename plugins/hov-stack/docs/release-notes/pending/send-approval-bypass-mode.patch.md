## Highlights

- In bypass mode, a Discord, Resend, WhatsApp or risky docker command that also writes a file is now refused with the reason. Claude Code can run such a command without asking.
- Edits to Claude Code's settings files now ask for your approval in bypass mode too.

## Details

In bypass mode Claude Code skips a hook's approval question when the tool call writes to one of its [protected paths](https://code.claude.com/docs/en/permission-modes#protected-paths), such as `.claude`, `.git` or `.bashrc`. A command's text does not always show where it writes, so the guards refuse any send that also writes a file. The refusal names the part that writes, such as `> out.json`; run the send again as its own command and you are asked as before. The settings files are now covered by three native `ask` rules, which hold in bypass mode. They match any file named `settings.json`, `settings.local.json` or `managed-settings.json`, as the guard always has.
