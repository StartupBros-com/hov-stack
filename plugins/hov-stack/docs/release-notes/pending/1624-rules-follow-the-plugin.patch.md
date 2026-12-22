## Highlights

- Claude's tool rules now follow plugin updates. If you installed only the plugins, run `/hov-setup` once more: after that, a reworded rule reaches your new sessions without another run.
- On a plugin-only install, the setup messages now say to run `/hov-setup`, not a `./setup` you do not have.

## Details

- `/hov-setup` used to copy each tool's lines into `~/.claude/rules/hov-stack-tools.md`, so they stayed as they were until someone ran it again. On a plugin-only install that file now imports the lines from the `hov` marketplace folder Claude Code keeps under `~/.claude/plugins`, which its plugin updates refresh.
- A plugin update alone does not rewrite a file that `/hov-setup` has already written. It keeps its copied lines until the next run.
- That folder follows this repository's `main`, so a reworded rule can arrive shortly before the plugin release that lists it.
- `/hov-setup` still decides which tools get lines. Run it again after you add a tool.
- Lines are still copied when the marketplace was added from a folder of your own, when its folder has no file for a tool, or when the path to it holds a character an import line would have to escape.
- If you remove the `hov` marketplace, the imported lines stop loading.
- Checkouts installed with `./setup` are unchanged: they keep copied lines, and `./setup --sync` refreshes them.
