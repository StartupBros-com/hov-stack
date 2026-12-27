## Highlights

- Testing a candidate from inside its own repository no longer runs that repository's startup hooks or starts its MCP servers.

## Details

A headless run (`claude -p`) shows no trust prompt, so in a stranger's clone it ran the clone's SessionStart hook and started the server in its `.mcp.json`. Trial runs now pass `--setting-sources user --strict-mcp-config`, unless those hooks or servers are what is being tested.
