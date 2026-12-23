# Launch films

For a launch film, teaser, trailer, sizzle or social clip: a short film that makes someone want the product. A walkthrough or tour that has to show how the product really behaves uses [workflow.md](workflow.md) instead. Recordings the user already has are cut with RecordedTour (route 5 in [SKILL.md](../SKILL.md)), even when they call the result a trailer.

## Pick one direction

| The film                                                                                                  | Read                                                                                                                                         |
| --------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| The interface is the star: close, tilted shots of the product in black, with thin focus and a slow camera | [cinematic.md](launch/cinematic.md), then [look.md](launch/look.md) for exact values and [shot-list-example.md](launch/shot-list-example.md) |
| The idea is the star: one invented world grown from what the product is, moving camera, music             | [motion-graphics.md](launch/motion-graphics.md)                                                                                              |

Follow one, not a blend; they disagree about music, camera speed and text on purpose. If the request doesn't settle it, take cinematic for a product with a screen worth looking at and motion graphics for a tool whose work is invisible.

## Rules that win over both

- **The brief decides length, frame rate, size, sound and end card.** Their numbers are defaults.
- **Pinned tools only.** "Any rendering stack" means what the plugin pins (Remotion, Playwright) plus the installed Chrome and FFmpeg. If a shot needs anything else, name it and ask before installing it.
- **Film code stays out of the plugin folder,** which an update throws away. Put it in a new folder in the user's project (or a scratch folder) and link the pinned packages in after the install in [SKILL.md](../SKILL.md): `ln -sfn <plugin>/node_modules <film>/node_modules` (run it again after an update; never run an install there). In a git repository, put `node_modules` with no trailing slash in `<film>/.gitignore`: `node_modules/` does not match a link. Run the `.mjs` scripts with `node` from that folder. Playwright: `import { chromium } from 'playwright-capture-runtime'`, then `chromium.launch({ channel: 'chrome' })`. Remotion: `@remotion/bundler` and `@remotion/renderer`, always with `browserExecutable` set to the installed Chrome, or it downloads its own.
- **Rebuilt interface, real content.** Both rebuild the interface so it can move. Commands, output, labels and numbers on screen come from running the real product on made-up data, or from its docs. A film made for one named recipient uses that recipient's own read-only account instead, as [SKILL.md](../SKILL.md) requires. The report lists what was rebuilt or staged, and a rebuilt screen is never called a recording.
- **Every claim has a source.** List each line of on-screen text with where it comes from. A claim that needs a footnote gets a narrower headline.
- **Nothing private in frame.** The data boundaries in [SKILL.md](../SKILL.md) apply to a rebuilt screen too.
- **Frames are a pure function of time.** Port the CSS recipes to frame-driven values; no CSS transitions, clocks or unseeded randomness.
- **Music.** A score synthesized in code needs no licence record. Any other track needs a source, licence and licence record allowed under Music in [SKILL.md](../SKILL.md). Loudness follows the direction file.
- **Stay local.** Render, hand over the path, and publish nothing.

## Before the final render

Write the shot list first: for each shot, its camera move and the one change the viewer watches. Redesign any shot that comes down to "a card, panel or list appears" under a headline. That is a slide deck, and it is what these films turn into without direction.

Render a draft, tile each shot into a contact sheet, and look at it before spending a full render. The plugin's `verify` commands check its built-in compositions, not a custom film, so check the file itself with FFprobe (codec, size, frame rate, duration, decoded frames) and say that sound was measured, not heard.
