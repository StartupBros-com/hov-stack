## Highlights

- On Windows, a PowerShell delete is checked at the moment PowerShell knows which folder it means, also inside a .ps1 script. This needs Claude Code with permissions bypassed.
- Naming a folder to allow its delete now works from PowerShell. In 0.1.11 the refusal said how to do that, and then refused again.
- A PowerShell or npm script on Windows that calls a cloud tool such as terraform or hcloud is now checked too.

## Details

- `Remove-Item -Recurse $folder` is refused when the folder turns out to be a project, a home folder or a disk, also when a pipeline, a wildcard or a `.ps1` script names it. It costs about 50 ms per command that deletes a folder.
- A folder that a variable was given in the same command is known when the command is read, in every permission mode.
- In the other permission modes hov-guard puts nothing in front of a PowerShell command, because Claude Code would then ask about every one of them. There Claude Code looks at what a `Remove-Item` names by itself.
- To allow one delete, put `$env:HOV_GUARD_REMOVE = 'C:\path\to\folder';` in front of the command. The refusal prints that line. `*` allows nothing.
- A new PowerShell process, such as `powershell -File clean.ps1`, is still not checked inside. The README lists the limits.
- Linux and macOS work as before.
