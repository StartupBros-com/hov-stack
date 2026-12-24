## Highlights

- The data CLI skill now says that a Discord or Resend write is refused, not asked about, in bypass mode when the same command also writes a file.

## Details

Run a send as its own command. Claude Code 2.1.354 and later skips a hook's approval question in bypass mode for a command that also writes a file, so the shell guards refuse such a command.
