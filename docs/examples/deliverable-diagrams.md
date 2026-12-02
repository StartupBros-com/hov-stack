# plain: Fictional workflow | Check claims before writing the page.

The source is read once. Grouping and checking can happen separately, but the page needs both.

```graph
flowchart LR
Read[Read sources] --> Group[Group evidence]
Read --> Check[Check claims]
Group --> Page[Write page]
Check --> Page
```

## plain: Another direction | A short dependency chain can run down the page.

```graph
flowchart TD
Collect[Collect observations] --> Verify[Verify each claim]
Verify --> Explain[Explain the result]
```

## plain: Local media | Keep screenshots beside their source page.

Use a `media` fence with one `images/example.png | Caption` row per image. Paths are relative
to this Markdown file unless absolute. Images appear in a two-column grid, or one column on a
narrow screen. Captions also serve as alternative text.

A row ending in `.mp4`, `.webm`, `.mov`, `.mp3`, `.wav`, `.ogg` or `.m4a` becomes a file link,
not a player. Files must exist; missing files and unsupported syntax produce diagnostics.
Nothing uploads, runs a script or fetches a network resource.
