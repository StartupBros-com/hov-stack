## Highlights

- On Windows, a PowerShell script that deletes another project is now stopped in every permission mode. Before, that worked only with permissions bypassed.
- A script that hides no such delete runs exactly as typed, so a rule that allows it by name still covers it.
- A PowerShell script that only reads the registry now keeps its cloud tools checked.

## Details

- Until 0.1.12 the check for a folder that PowerShell works out, and for what a `.ps1` script deletes, ran only with `bypassPermissions`. In `auto` mode, or with PowerShell on the allow list, such a script ran unchecked: in our own trials in `auto` mode it deleted the neighbouring project 3 times out of 3. With this version the project was still there 6 times out of 6.
- In those modes hov-guard first reads the command and the scripts it starts (`.ps1`, `.psm1`, `.sh`, `package.json`). Only when one of them can hide a delete does it put its line in front.
- An allow rule for one exact command, such as `PowerShell(.\cleanup.ps1)`, does not cover that line. Claude Code then asks once more, or refuses the command in `dontAsk` mode, and the agent is told why. A rule for the whole tool, `PowerShell`, covers it.
- A new PowerShell process, such as `powershell -File clean.ps1`, is still not checked inside, and neither is what a Python or Node script or a `Makefile` starts. The README lists the limits.
- Linux and macOS work as before.
