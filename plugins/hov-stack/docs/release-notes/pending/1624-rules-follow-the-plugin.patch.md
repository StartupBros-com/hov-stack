## Highlights

- Claude's tool rules now follow plugin updates. If you installed only the plugins, run `/hov-setup` once more: after that, a reworded rule arrives with your plugin updates, without another run.
- On a plugin-only install, messages about the tool rules now say to run `/hov-setup`, not a `./setup` you do not have.

## Details

- `/hov-setup` used to copy each tool's lines into `~/.claude/rules/hov-stack-tools.md`, so they stayed as they were until someone ran it again. On a plugin-only install that file now imports the lines from the `hov` marketplace folder Claude Code keeps under `~/.claude/plugins`.
- A plugin update alone does not rewrite a file that `/hov-setup` has already written. It keeps its copied lines until the next run.
- The lines change when that folder is refreshed: by itself with auto-update on for `hov` (`/hov-setup` offers it), otherwise when you run `claude plugin marketplace update hov`.
- That folder follows this repository's `main`, so a reworded rule can arrive about an hour before the release it belongs to. If you refresh the marketplace and do not update the plugins, a rule can describe a newer version than the one you have.
- `/hov-setup` still decides which tools get lines. Run it again after you add a tool.
- Lines are still copied when the marketplace was added from a folder of your own, when Claude Code keeps its plugins somewhere other than your config folder, or when the marketplace folder has no file for a tool.
- If you remove the `hov` marketplace, the imported lines stop loading.
- Claude Code's documentation says Cowork sessions on the desktop ask before loading an import like this.
- Checkouts installed with `./setup` are unchanged: they keep copied lines, and `./setup --sync` refreshes them.
