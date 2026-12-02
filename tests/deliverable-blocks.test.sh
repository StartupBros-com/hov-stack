#!/usr/bin/env bash
# deliverable-blocks.test.sh — page blocks, the measured line and the SVG filter.
#
# WHY THIS EXISTS
#   Every page shown to the operator passes bin/open-deliverable, and most are written with no
#   page-writing skill loaded. So the opener is where a page gets counted (words showing, words
#   before the first picture, table size) and where ready-made parts are offered: fenced blocks
#   the Markdown renderer draws. harness/deliverable-locations.md ("Page blocks and the measured
#   line") has the reasoning. If a block stops rendering, the count drifts from what the reader
#   faces, the help text states a limit the code no longer uses, or the SVG filter lets a script
#   through, every page written this way regresses at once.
#   Nothing here opens a real browser: launches go to a stand-in named by DELIVERABLE_BROWSER.
set -uo pipefail

SELF=$(readlink -f "${BASH_SOURCE[0]}")
REPO=$(cd -P "$(dirname "$SELF")/.." && pwd)
BIN=$REPO/bin/open-deliverable
RENDER=$REPO/lib/deliverable-render.js
[ -x "$BIN" ] || { echo "FAIL: $BIN missing or not executable"; exit 1; }

pass=0; fail=0
ok()   { pass=$((pass+1)); }
bad()  { fail=$((fail+1)); echo "FAIL: $*"; }
has()  { grep -Fq -- "$2" <<<"$1"; }
lacks() { ! grep -Fq -- "$2" <<<"$1"; }

tmp=$(mktemp -d /tmp/deliverable-blocks-test.XXXXXX) || exit 1
trap 'rm -rf "$tmp"' EXIT
export XDG_CACHE_HOME="$tmp/cache"
unset DELIVERABLE_MEASURE DELIVERABLE_RAW DELIVERABLE_BROWSER
words() { yes word | head -n "$1" | tr '\n' ' '; }

# 1. --kit prints the parts list and names every block.
kit=$("$BIN" --kit 2>&1); rc=$?
[ "$rc" -eq 0 ] && ok || bad "--kit: rc=$rc out=$kit"
for b in stats bars trend flow fanin verdict compare ask svg fold; do
  has "$kit" "  \`\`\`$b " && ok || bad "--kit does not list the $b block" # the name, then its description
done

# 2. --help names the two flags and the switch that prints the count after every open, and ends
#    with the last line of the header it prints.
help=$("$BIN" --help 2>&1); rc=$?
[ "$rc" -eq 0 ] && has "$help" '--kit' && has "$help" '--measure' && has "$help" 'DELIVERABLE_MEASURE=1' && ok || bad "--help: rc=$rc"
has "$(tail -n 1 <<<"$help")" '--raw from the environment.' && ok || bad "--help is cut short or runs into the next comment: $(tail -n 1 <<<"$help")"
# The parts list answers what four test sessions reported as a contradiction: the rule
# says a page is designed HTML, and a .md page built from the parts is that page.
has "$kit" 'designed HTML' && has "$kit" 'open-deliverable --measure' && ok || bad "--kit does not say a .md page opens as designed HTML, or does not name --measure"

# 3. --measure refuses what it cannot measure: a URL, a file that is not a page, a missing file.
printf 'plain\n' > "$tmp/notes.txt"
out=$("$BIN" --measure 'https://example.com/a.html' 2>&1); rc=$?
[ "$rc" -eq 2 ] && has "$out" '--measure takes a local .md or .html file' && ok || bad "measure url: rc=$rc out=$out"
out=$("$BIN" --measure "$tmp/notes.txt" 2>&1); rc=$?
[ "$rc" -eq 2 ] && has "$out" '--measure takes a local .md or .html file' && ok || bad "measure non-page: rc=$rc out=$out"
out=$("$BIN" --measure "$tmp/absent.md" 2>&1); rc=$?
[ "$rc" -eq 2 ] && has "$out" 'no such file' && ok || bad "measure missing: rc=$rc out=$out"

# 4. A bare copy of the script (no lib/ beside it) still opens pages; it has no parts list and
#    nothing to measure with, and says so instead of printing a wrong count.
mkdir -p "$tmp/alone/bin" && cp "$BIN" "$tmp/alone/bin/open-deliverable"
printf '# T\n\nbody\n' > "$tmp/small.md"
out=$("$tmp/alone/bin/open-deliverable" --kit 2>&1); rc=$?
[ "$rc" -eq 2 ] && ok || bad "bare --kit: rc=$rc out=$out"
out=$("$tmp/alone/bin/open-deliverable" --measure "$tmp/small.md" 2>&1); rc=$?
[ "$rc" -eq 3 ] && has "$out" 'cannot measure' && ok || bad "bare --measure: rc=$rc out=$out"

if ! command -v node >/dev/null 2>&1; then
  echo "skip: node not on PATH, rendering and measuring cases 5-16 not run" >&2
else
  # 5. The help text states the limits the code uses, and the parts list names every block the
  #    renderer draws. Either can drift silently otherwise: agents read both before writing.
  limits=$(node -e 'const r = require(process.argv[1]); const L = r.LIMITS; console.log([L.words, L.lead, L.wordsBeforePicture, L.cols, L.rows, L.bigChars, r.STAT_WHO_CHARS].join(" ")); console.log(r.BLOCK_NAMES.join(" "))' "$RENDER")
  read -r L_WORDS L_LEAD L_PIC L_COLS L_ROWS L_BIG L_WHO <<<"$(sed -n 1p <<<"$limits")"
  flat=$(tr -d '#' <<<"$help" | tr '\n' ' ' | tr -s ' ')
  has "$flat" "at most $L_WORDS words showing" && has "$flat" "within the first $L_LEAD," && has "$flat" "passes $L_PIC words" \
    && has "$flat" "at most $L_COLS columns and $L_ROWS rows" && ok || bad "--help does not state the limits in LIMITS ($limits)"
  kflat=$(tr '\n' ' ' <<<"$kit" | tr -s ' ')
  has "$kflat" "$L_WORDS words showing, the answer within the first $L_LEAD, a picture once past $L_PIC words, tables of at most $L_COLS columns and $L_ROWS rows" \
    && has "$kflat" "at most $L_BIG characters" && ok || bad "--kit does not state the limits in LIMITS ($limits)"
  has "$kflat" "a name runs to $L_WHO characters" && ok || bad "--kit does not state how long a name above a big number may be ($L_WHO)"
  for b in $(sed -n 2p <<<"$limits"); do
    has "$kit" "  \`\`\`$b " && ok || bad "the renderer draws a $b block that --kit does not list"
  done

  # 6. A page with no block renders as before: no designed-page class, no cards, alt text kept.
  mkdir -p "$tmp/img" && printf 'x' > "$tmp/img/a.png"
  cat > "$tmp/plain.md" <<'MD'
# Plain report

Lead line.

## Findings

![chart](img/a.png)

```python
print(1)
```
MD
  node "$RENDER" "$tmp/plain.md" "$tmp/plain.html" || bad "plain page did not render"
  plain=$(sed '/<style>/,/<\/style>/d' "$tmp/plain.html" 2>/dev/null) # the stylesheet names the block classes on every page
  [ -n "$plain" ] && lacks "$plain" 'k-page' && lacks "$plain" 'k-card' && lacks "$plain" 'data-block=' && ok || bad "plain page was drawn as a designed page"
  has "$plain" 'alt="chart"' && ok || bad "image alt text lost"
  has "$plain" '<pre data-lang="python">' && ok || bad "an ordinary code fence is no longer a code block"

  # 7. Every block renders, tagged with its name; second-level headings become cards.
  cat > "$tmp/page.md" <<'MD'
# The nightly job is slow because of *one* stage.

Three stages are flat and one has doubled.

```stats
bad: 3.6 h | index stage | was 1.4 h
good: 4 of 4 | other stages | `code` and <b>raw</b>
```

## Where the time goes

```bars
index | 12900
fetch | 300
```

```trend
18 Nov | 5150
21 Nov | 7810
24 Nov | 12900
```

```flow
Fetch | 3 min
warn: Index | 3.6 h
```

## What to do

```verdict
good: Publish | fine
bad: Index | slow
```

```compare
bad: Before
One **bold** line.
---
good: After
Another line.
```

```ask
Stop the full check? | It gets removed.
```

```svg
<svg viewBox="0 0 10 10"><circle class="f-good" r="2"/></svg>
```

```fold Every night
| Night | Seconds |
|---|---|
| 18 Nov | 5150 |
```
MD
  node "$RENDER" "$tmp/page.md" "$tmp/page.html" || bad "block page did not render"
  page=$(cat "$tmp/page.html" 2>/dev/null)
  has "$page" 'class="k-page"' && ok || bad "block page has no designed-page class"
  for b in stats bars trend flow verdict compare ask svg; do
    has "$page" "data-block=\"$b\"" && ok || bad "block $b did not render"
  done
  has "$page" '<details class="k-fold"><summary>Every night</summary>' && ok || bad "fold did not render as a closed details element"
  [ "$(grep -o '<section class="k-card"' <<<"$page" | wc -l)" -eq 2 ] && ok || bad "expected one card per second-level heading"
  has "$page" 'k-stat t-bad' && has "$page" 'k-step t-warn' && has "$page" 'k-v t-good' && has "$page" 'k-panel t-bad' && ok || bad "row tones not applied"
  has "$page" 'k-compare k-n2' && has "$page" '<strong>bold</strong>' && ok || bad "compare panels: count class or Markdown body missing"
  has "$page" '<code>code</code>' && has "$page" '&lt;b&gt;raw&lt;/b&gt;' && ok || bad "a cell's inline code was lost or its HTML was not escaped"
  # The page policy holds on a designed page: no script, nothing loaded from the network.
  grep -Fqi '<script' <<<"$page" && bad "designed page carries a script element" || ok
  has "$page" "default-src 'none'" && ok || bad "designed page lost its content-security policy"

  # 8. What is counted on a Markdown page: the title is not, headings and block text are, a
  #    fold's body is counted apart.
  { printf '# Title here\n\n'; words 10; printf '\n\n## Head two\n\n'; words 290; printf '\n'; } > "$tmp/a.md"
  out=$(node "$RENDER" --measure "$tmp/a.md" 2>&1)
  [ "$out" = 'page: 302 words, 0 pictures, 10 words before the first one (within budget)' ] && ok || bad "short page: $out"
  { printf '# Title here\n\n'; words 10; printf '\n\n```stats\ngood: 3 of 4 | label words here | note\n```\n\n## Head two\n\n'; words 390; printf '\n'; } > "$tmp/c.md"
  out=$(node "$RENDER" --measure "$tmp/c.md" 2>&1)
  [ "$out" = 'page: 409 words, 1 picture, 10 words before the first one (within budget)' ] && ok || bad "page with a block: $out"
  { printf '# Title here\n\n'; words 10; printf '\n\n## Head two\n\n'; words 50; printf '\n\n```fold Raw numbers\n'; words 800; printf '\n```\n'; } > "$tmp/d.md"
  out=$(node "$RENDER" --measure "$tmp/d.md" 2>&1)
  [ "$out" = 'page: 62 words, 0 pictures, 10 words before the first one, 800 more words folded (within budget)' ] && ok || bad "folded text: $out"

  # 9. Each limit trips on its own page, so a regression in one cannot hide behind another.
  { printf '# Title here\n\n'; words 10; printf '\n\n## Head two\n\n'; words 390; printf '\n'; } > "$tmp/b.md"
  out=$(node "$RENDER" --measure "$tmp/b.md" 2>&1)
  has "$out" 'over: no picture' && lacks "$out" '(within budget)' && ok || bad "long page with no picture: $out"
  { printf '# Title here\n\n'; words 70; printf '\n\n```stats\n1 | one\n```\n\n## Head two\n\n'; words 700; printf '\n'; } > "$tmp/f.md"
  out=$(node "$RENDER" --measure "$tmp/f.md" 2>&1)
  has "$out" "over: 774 words on the page (budget $L_WORDS)" && has "$out" "over: 70 words before the first picture or section (budget $L_LEAD)" && ok || bad "word and lead limits: $out"
  { printf '# T\n\n'; words 5; printf '\n\n| a | b | c | d | e | f |\n|---|---|---|---|---|---|\n'; for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13; do printf '| 1 | 2 | 3 | 4 | 5 | 6 |\n'; done; } > "$tmp/e.md"
  out=$(node "$RENDER" --measure "$tmp/e.md" 2>&1)
  has "$out" "over: a table has 6 columns (limit $L_COLS)" && has "$out" "over: a table has 13 rows (limit $L_ROWS)" && ok || bad "table limits: $out"

  # 10. A block that cannot be drawn says so on the measured line instead of failing silently.
  { printf '# T\n\n'; words 5; printf '\n\n```trend\n1 Jan | 5\n```\n'; } > "$tmp/g.md"
  out=$(node "$RENDER" --measure "$tmp/g.md" 2>&1)
  has "$out" 'over: trend: needs at least two' && ok || bad "one-point trend: $out"
  { printf '# T\n\n'; words 5; printf '\n\n```svg\nno drawing here\n```\n'; } > "$tmp/n.md"
  out=$(node "$RENDER" --measure "$tmp/n.md" 2>&1)
  has "$out" 'over: svg: no <svg> element in the block, nothing drawn' && ok || bad "svg block with no svg: $out"

  # A part given more text than it was drawn for must not spill out of its box: a big number
  # is sized to its length and, past the limit, reported; a flow of five or more steps is laid
  # out in rows; long verdict text is set in body type. A test session's screenshot found all
  # three while the count still said "within budget".
  cat > "$tmp/long.md" <<'MD'
# T

Lead.

```stats
bad: 86 to 215 min | index stage time
good: about 11 minutes | the other stages
```

```flow
One | a
Two | b
Three | c
Four | d
Five | e
Six | f
```

```verdict
bad: Index | this verdict runs well past the length a display line can hold in its box
good: Publish | fine
```
MD
  node "$RENDER" "$tmp/long.md" "$tmp/long.html" || bad "long-text page did not render"
  long=$(sed '/<style>/,/<\/style>/d' "$tmp/long.html" 2>/dev/null)
  # Both numbers are drawn at the size the longer one (16 characters) needs, not 13 and 16.
  [ "$(grep -o 'class="k-big" style="--n:16"' <<<"$long" | wc -l)" -eq 2 ] && lacks "$long" 'style="--n:13"' && ok || bad "the numbers of one stats block are not sized to the longest of them"
  # The cards of a row share their lines only while a card is not itself a measured box: a
  # container-type on the card turns the shared lines off with no error.
  card=$(grep -F '.k-stat {' "$tmp/long.html")
  has "$card" 'grid-template-rows: subgrid' && lacks "$card" 'container-type' && has "$(cat "$tmp/long.html")" '.k-stat > .k-fit { grid-row: 2; container-type: inline-size; }' && ok || bad "a stats card no longer shares its row's lines, or the number lost the box it is measured against"
  has "$long" 'class="k-flow k-many" style="--cols:3"' && ok || bad "a six-step flow is not laid out in rows"
  has "$long" 'k-v t-bad k-long' && lacks "$long" 'k-v t-good k-long' && ok || bad "long verdict text is not set apart from short"
  short=$(sed '/<style>/,/<\/style>/d' "$tmp/page.html" 2>/dev/null)
  [ -n "$short" ] && lacks "$short" 'k-many' && lacks "$short" 'k-long' && ok || bad "a short flow or verdict got the long layout"
  out=$(node "$RENDER" --measure "$tmp/long.md" 2>&1)
  has "$out" "over: stats: \"86 to 215 min\" is 13 characters (limit $L_BIG)" && has "$out" "over: stats: \"about 11 minutes\" is 16 characters (limit $L_BIG)" && ok || bad "a big number past the limit is not reported: $out"
  [ "$(grep -c 'over: stats:' <<<"$(node "$RENDER" --measure "$tmp/page.md" 2>&1)")" -eq 0 ] && ok || bad "a short big number was reported"

  # 11. The SVG filter: a drawing keeps its shapes and loses everything that could run or load.
  #     Elements left open are closed, so a broken drawing cannot swallow the rest of the page.
  cat > "$tmp/h.md" <<'MD'
# T

```svg
<svg viewBox="0 0 10 10" onload="x()"><script>alert(1)</script><g><circle r="1" style="fill:url(http://example.com/a)"/><a href="javascript:alert(2)"><text>hi</text></a><foreignObject><div>fo</div></foreignObject><rect class="f-good" width="2" height="2">
```
MD
  node "$RENDER" "$tmp/h.md" "$tmp/h.html" || bad "svg page did not render"
  fig=$(sed -n '/<figure class="k-svg"/,/<\/figure>/p' "$tmp/h.html" | tr -d '\n')
  has "$fig" '<circle r="1"' && has "$fig" 'class="f-good"' && ok || bad "svg filter dropped an allowed shape: $fig"
  lacks "$fig" 'alert' && lacks "$fig" 'onload' && lacks "$fig" 'javascript' && lacks "$fig" 'example.com' && ! grep -Fqi 'foreignobject' <<<"$fig" && ok || bad "svg filter let something through: $fig"
  has "$fig" '</rect></g></svg></figure>' && ok || bad "svg filter left an element open: $fig"
  out=$(node "$RENDER" --measure "$tmp/h.md" 2>&1)
  has "$out" 'over: svg: <script> is not allowed and was dropped' && ok || bad "dropped svg element not reported: $out"

  # 12. A hand-written HTML page is measured from its text: title, script, style and folded text
  #     are not words showing; an svg is a picture.
  printf '<!doctype html><title>tab name</title><style>p{color:red}</style><h1>Hand page</h1><p>%s</p><svg><text>label inside</text></svg><details><summary>More</summary><p>%s</p></details><script>var hidden = "a b c";</script>' "$(words 40)" "$(words 30)" > "$tmp/i.html"
  out=$(node "$RENDER" --measure "$tmp/i.html" 2>&1)
  has "$out" 'page: 40 words, 1 picture, 40 words before the first one, ' && has "$out" 'more words folded (within budget)' && ok || bad "html page: $out"
  printf '<!doctype html><title>t</title><h1>Hand page</h1><p>%s</p><h2>Next</h2><p>%s</p>' "$(words 20)" "$(words 400)" > "$tmp/j.html"
  out=$(node "$RENDER" --measure "$tmp/j.html" 2>&1)
  has "$out" 'page: 421 words, 0 pictures, 20 words before the first one' && has "$out" 'over: no picture' && ok || bad "long html page: $out"

  # 13. The example in the parts list is itself a page within the limits, drawn from blocks.
  sed -n '/^Example$/,$p' "$REPO/lib/deliverable-blocks.txt" | sed -e 1d -e 's/^  //' > "$tmp/example.md"
  node "$RENDER" "$tmp/example.md" "$tmp/example.html" || bad "the parts list's example did not render"
  ex=$(cat "$tmp/example.html" 2>/dev/null)
  has "$ex" 'data-block="trend"' && has "$ex" 'data-block="flow"' && has "$ex" 'class="k-fold"' && ok || bad "the parts list's example no longer draws its blocks"
  out=$(node "$RENDER" --measure "$tmp/example.md" 2>&1)
  has "$out" '(within budget)' && ok || bad "the parts list's example is past the limits: $out"

  # 14. open-deliverable --measure prints the renderer's line and opens nothing.
  cat > "$tmp/browser" <<'SH'
#!/bin/sh
printf '%s\n' "$1" >> "$(dirname "$0")/opened.log"
SH
  chmod +x "$tmp/browser"
  # The launch is detached, so the stand-in's log is polled, for five seconds at most.
  opens() { [ -f "$tmp/opened.log" ] && wc -l < "$tmp/opened.log" || echo 0; }
  opened() { local n=0; while [ "$n" -lt 50 ] && [ "$(opens)" -lt "$1" ]; do sleep 0.1; n=$((n+1)); done; [ "$(opens)" -eq "$1" ]; }
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" --measure "$tmp/a.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ "$out" = 'page: 302 words, 0 pictures, 10 words before the first one (within budget)' ] && ok || bad "opener --measure: rc=$rc out=$out"
  [ ! -e "$tmp/opened.log" ] && ok || bad "--measure opened the page"

  #     A page past a limit gets the reasons and a way to fix them that fits how it was
  #     written: blocks for a Markdown page, a fold for a hand-written one.
  out=$("$BIN" --measure "$tmp/f.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" '  over: 774 words on the page' && has "$out" 'short Markdown blocks' && lacks "$out" '<details>' && ok || bad "--measure of a long .md page: rc=$rc out=$out"
  lacks "$out" 'It is open as it is.' && ok || bad "--measure claimed the page is open: $out"
  out=$("$BIN" --measure "$tmp/j.html" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'over: no picture' && has "$out" 'inside a <details> element is folded' && has "$out" 'role="img"' && lacks "$out" 'short Markdown blocks' && ok || bad "--measure of a long .html page: rc=$rc out=$out"

  # A hand-written page marks a picture in more ways than an svg: a <figure>, or role="img" on
  # a chart drawn from styled boxes. Four of twelve test pages had such a chart and were told
  # "no picture". Each is counted once, and a chart with neither mark is not counted.
  {
    printf '<!doctype html><title>T</title><h1>T</h1><p>%s</p>\n' "$(words 20)"
    printf '<div class="chart" role="img" aria-label="bars"><div class="bar"></div></div>\n'
    printf '<figure><svg viewBox="0 0 1 1"></svg><figcaption>one two</figcaption></figure>\n'
    printf '<svg role="img" viewBox="0 0 1 1"></svg>\n'
    printf '<h2>More</h2><p>%s</p>\n' "$(words 400)"
  } > "$tmp/k.html"
  out=$(node "$RENDER" --measure "$tmp/k.html" 2>&1)
  has "$out" 'page: 423 words, 3 pictures, 20 words before the first one (within budget)' && ok || bad "figure and role=img pictures: $out"
  {
    printf '<!doctype html><title>T</title><h1>T</h1><p>%s</p>\n' "$(words 20)"
    printf '<div class="chart"><div class="bar"></div></div>\n'
    printf '<h2>More</h2><p>%s</p>\n' "$(words 400)"
  } > "$tmp/l.html"
  out=$(node "$RENDER" --measure "$tmp/l.html" 2>&1)
  has "$out" ', 0 pictures,' && has "$out" 'over: no picture' && ok || bad "an unmarked box chart: $out"

  # 15. An open of a page past the limits prints the launch line and one more line, never more:
  #     the limits the page is past and the two commands that say how to fix it. It is the one
  #     place a session that never read the help hears the limits; the whole count after every
  #     open stays opt-in (harness/deliverable-locations.md, "Page blocks and the measured
  #     line"). The page is open either way, and DELIVERABLE_MEASURE=0 keeps the open silent.
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/f.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$(sed -n 1p <<<"$out")" 'launched: ' && [ "$(wc -l <<<"$out")" -eq 2 ] && ok || bad "an open of a page past the limits did not print two lines: rc=$rc out=$out"
  line=$(sed -n 2p <<<"$out")
  case $line in
    'over the page budget: 774 words on the page (budget 700); 70 words before the first picture or section (budget 60). It is open as it is. `open-deliverable --measure '*'/f.md` says how to fix it; `open-deliverable --kit` lists ready-made parts.') ok ;;
    *) bad "the line for a page past the limits: $line" ;;
  esac
  lacks "$out" 'page: ' && lacks "$out" '  over:' && lacks "$out" 'two minutes' && ok || bad "an open printed the whole count without being asked: $out"
  opened 1 && ok || bad "the stand-in browser was not started"
  out=$(DELIVERABLE_MEASURE=0 DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/f.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'launched: ' && [ "$(wc -l <<<"$out")" -eq 1 ] && ok || bad "DELIVERABLE_MEASURE=0: rc=$rc out=$out"

  # 16. DELIVERABLE_MEASURE=1 adds the count after the launch line, for a local page only. A
  #     page past a limit is open either way, and the advice says so.
  out=$(DELIVERABLE_MEASURE=1 DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/a.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$(sed -n 1p <<<"$out")" 'launched: ' && [ "$(sed -n 2p <<<"$out")" = 'page: 302 words, 0 pictures, 10 words before the first one (within budget)' ] && ok || bad "asked-for count, page within the limits: rc=$rc out=$out"
  lacks "$out" 'over:' && lacks "$out" 'open-deliverable --kit' && ok || bad "a page within the limits got advice: $out"
  out=$(DELIVERABLE_MEASURE=1 DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/f.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'launched: ' && has "$out" '  over: 774 words on the page' && ok || bad "asked-for count, page past the limits: rc=$rc out=$out"
  has "$out" 'open-deliverable --kit' && has "$out" 'It is open as it is.' && ok || bad "a page past the limits got no way to fix it: $out"
  opened 4 && ok || bad "a page past the limits was not opened"
  out=$(DELIVERABLE_MEASURE=1 DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/i.html" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'page: 40 words, 1 picture' && ok || bad "asked-for count on an html page: rc=$rc out=$out"
  out=$(DELIVERABLE_MEASURE=1 DELIVERABLE_BROWSER="$tmp/browser" "$BIN" 'https://example.com/' 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'launched: ' && lacks "$out" 'page:' && ok || bad "asked-for count on a url: rc=$rc out=$out"
  out=$(DELIVERABLE_MEASURE=1 DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/notes.txt" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && lacks "$out" 'page:' && ok || bad "asked-for count on a file that is not a page: rc=$rc out=$out"
  out=$(DELIVERABLE_MEASURE=1 DELIVERABLE_BROWSER="$tmp/browser" "$BIN" --print "$tmp/f.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && lacks "$out" 'page:' && ok || bad "--print measured the page: rc=$rc out=$out"
  out=$(DELIVERABLE_MEASURE=1 DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/f.md" 2>&1)
  lacks "$out" 'over the page budget' && ok || bad "the asked-for count and the one line both printed: $out"

  # 16b. With nothing set, the one line is for a local page past a limit or with a broken block
  #      and for nothing else: not a page within the limits, a URL, a file that is not a page,
  #      or --print. It names what a hand-written page is past as well and quotes a path a
  #      shell would split. A file past 20 MB, a page that takes too long to measure and a
  #      named pipe are opened and left unmeasured. A bare copy of the script has nothing to
  #      measure with and stays silent rather than guess.
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/a.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'launched: ' && [ "$(wc -l <<<"$out")" -eq 1 ] && ok || bad "an open of a page within the limits printed more than its launch line: rc=$rc out=$out"
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/i.html" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ "$(wc -l <<<"$out")" -eq 1 ] && ok || bad "an open of a hand-written page within the limits: rc=$rc out=$out"
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" 'https://example.com/' 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'launched: ' && [ "$(wc -l <<<"$out")" -eq 1 ] && ok || bad "an open of a url: rc=$rc out=$out"
  { words 900; printf '\n'; } > "$tmp/long.txt"
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/long.txt" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ "$(wc -l <<<"$out")" -eq 1 ] && ok || bad "an open of a long file that is not a page: rc=$rc out=$out"
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" --print "$tmp/f.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && lacks "$out" 'over the page budget' && ok || bad "--print of a page past the limits: rc=$rc out=$out"
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/l.html" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ "$(wc -l <<<"$out")" -eq 2 ] && has "$(sed -n 2p <<<"$out")" 'over the page budget: no picture. It is open as it is.' && ok || bad "an open of a hand-written page past a limit: rc=$rc out=$out"
  cp "$tmp/f.md" "$tmp/long page.md"
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/long page.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ "$(wc -l <<<"$out")" -eq 2 ] && has "$(sed -n 2p <<<"$out")" '/long\ page.md` says how to fix it' && ok || bad "a path with a space in the one line: rc=$rc out=$out"
  printf '# T\n\nShort answer.\n\n```stats\n1234567890123456 | a number too long for its card\n```\n\n```trend\nonly | 1\n```\n' > "$tmp/m.md"
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/m.md" 2>&1); rc=$?
  # A broken block is not a matter of budget, so a page within every limit is not called over it.
  [ "$rc" -eq 0 ] && [ "$(wc -l <<<"$out")" -eq 2 ] && [[ "$(sed -n 2p <<<"$out")" == 'a stats block needs a fix; a trend block needs a fix. It is open as it is. `open-deliverable --measure '* ]] && lacks "$out" 'over the page budget' && ok || bad "an open of a page whose blocks reported problems: rc=$rc out=$out"
  # A page past a limit with a broken block says both, the block after the limits.
  { cat "$tmp/f.md"; printf '\n```stats\n1234567890123456 | a number too long for its card\n```\n'; } > "$tmp/n.md"
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/n.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ "$(wc -l <<<"$out")" -eq 2 ] && [[ "$(sed -n 2p <<<"$out")" == 'over the page budget: '*' words on the page (budget 700)'*'. Also, a stats block needs a fix. It is open as it is. '* ]] && ok || bad "an open of a page past a limit with a broken block: rc=$rc out=$out"
  # A file past 20 MB is opened and not read. This one is past the word limit and quick to
  # measure, so the line would be there if it had been read.
  node -e 'process.stdout.write("<!doctype html><title>T</title><p>" + "word ".repeat(4000001))' > "$tmp/huge.html"
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/huge.html" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'launched: ' && [ "$(wc -l <<<"$out")" -eq 1 ] && ok || bad "an open of a file past 20 MB was measured: rc=$rc out=$(cut -c1-300 <<<"$out")"
  rm -f "$tmp/huge.html"
  # Measuring stops after a second and a half. Unclosed tables take many times that to measure,
  # and this page is past the word limit, so without the stop the open would run long and then
  # print the line. With it the open returns with its launch line alone.
  node -e 'process.stdout.write("<!doctype html><title>T</title>" + "<table><tr><td>one</td>".repeat(120000))' > "$tmp/slow.html"
  SECONDS=0
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/slow.html" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'launched: ' && [ "$(wc -l <<<"$out")" -eq 1 ] && [ "$SECONDS" -lt 10 ] && ok || bad "an open of a page that is slow to measure: rc=$rc seconds=$SECONDS out=$(cut -c1-300 <<<"$out")"
  rm -f "$tmp/slow.html"
  # A named pipe with a page's name is not read: the open returns instead of waiting on it.
  if mkfifo "$tmp/pipe.html" 2>/dev/null; then
    DELIVERABLE_BROWSER="$tmp/browser" "$BIN" "$tmp/pipe.html" > "$tmp/pipe.out" 2>&1 &
    pid=$!; n=0
    while kill -0 "$pid" 2>/dev/null && [ "$n" -lt 80 ]; do sleep 0.1; n=$((n + 1)); done
    if kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null
      exec 9<>"$tmp/pipe.html"; exec 9>&- # lets whatever is still reading the pipe see its end
      bad "an open of a named pipe did not return: $(cat "$tmp/pipe.out")"
    else
      ok
    fi
    rm -f "$tmp/pipe.html"
  fi
  out=$(DELIVERABLE_BROWSER="$tmp/browser" "$tmp/alone/bin/open-deliverable" "$tmp/f.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && has "$out" 'launched: ' && lacks "$out" 'over the page budget' && lacks "$out" 'page: ' && ok || bad "a bare copy of the script claimed to have measured the page: rc=$rc out=$out"
  # The renderer's side of that line: nothing for a page within the limits, the reasons without
  # the advice for one past them, a broken block named with its article, and a usage error for a
  # file that is not a page.
  out=$(node "$RENDER" --over "$tmp/a.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ -z "$out" ] && ok || bad "--over of a page within the limits: rc=$rc out=$out"
  out=$(node "$RENDER" --over "$tmp/f.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ "$out" = 'over the page budget: 774 words on the page (budget 700); 70 words before the first picture or section (budget 60)' ] && ok || bad "--over of a page past the limits: rc=$rc out=$out"
  printf '# T\n\nShort answer.\n\n```svg\nnothing to draw\n```\n' > "$tmp/o.md"
  out=$(node "$RENDER" --over "$tmp/o.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ "$out" = 'an svg block needs a fix' ] && ok || bad "--over of a page with a broken svg block: rc=$rc out=$out"
  out=$(node "$RENDER" --over "$tmp/notes.txt" 2>&1); rc=$?
  [ "$rc" -eq 2 ] && has "$out" 'usage: deliverable-render.js --over' && ok || bad "--over of a file that is not a page: rc=$rc out=$out"
  # --measure still says everything --over leaves out.
  out=$(node "$RENDER" --measure "$tmp/m.md" 2>&1)
  has "$out" '  over: stats: "1234567890123456" is 16 characters (limit 12)' && has "$out" "  over: trend: needs at least two" && ok || bad "--measure lost a block's problem: $out"
  # 14. The shapes a designed page is written with besides blocks, each from plain rows: a tag on
  #     a heading, captions under a drawing, a small drawing beside text, a name above a big
  #     number, numbered chips, several things leading to one. The page title, the heading's
  #     anchor and the word count take the headline and the tag's words, never the tone word.
  cat > "$tmp/shapes.md" <<'MD'
# plain: Weekly check · the short version | Is the job faster yet? *No.*

It got slower again.

```svg
<svg viewBox="0 0 40 10"><circle cx="5" cy="5" r="2" class="f-bad"/><circle cx="25" cy="5" r="2" class="f-good"/></svg>
bad: Detour 1 | stop counts
good: The goal | a faster job
```

## bad: What has not changed | The index stage \* still & grows.

```stats
bad: 348 | Index: seconds a night | was 120
good: 29 | tests passing
```

```compare
First idea
~~~svg icon
<svg viewBox="0 0 10 10"><rect x="1" y="1" width="8" height="8" class="s-ink"/></svg>
~~~
Merge the pieces.
```

1. your outcome
2. where it stands
3. tasks last

```fanin
good: note with the order
note with no order | the control
Same first step | read the logs
```
MD
  node "$RENDER" "$tmp/shapes.md" "$tmp/shapes.html" || bad "shapes page did not render"
  shapes=$(sed '/<style>/,/<\/style>/d' "$tmp/shapes.html" 2>/dev/null)
  has "$shapes" '<title>Is the job faster yet? No.</title>' && ok || bad "the page title took the tag or the tone word: $(grep -F '<title>' <<<"$shapes")"
  has "$shapes" '<p class="k-eyebrow t-plain">Weekly check · the short version</p>
<h1 id="is-the-job-faster-yet-no">Is the job faster yet? <em>No.</em></h1>' && ok || bad "a tagged title did not get its line above it"
  # An escaped character and an ampersand in a tagged headline come out as text.
  has "$shapes" '<section class="k-card">
<p class="k-tag t-bad">What has not changed</p>
<h2 id="the-index-stage-still-grows">The index stage * still &amp; grows.</h2>' && ok || bad "a tagged heading did not get its tag inside the card, or its headline was mangled"
  has "$shapes" '</svg><figcaption class="k-caps" style="--cols:2"><div class="k-cap t-bad"><span>Detour 1</span>stop counts</div><div class="k-cap t-good"><span>The goal</span>a faster job</div></figcaption></figure>' && ok || bad "lines after the drawing did not become captions"
  has "$shapes" '<div class="k-who">Index</div><div class="k-fit"><div class="k-big" style="--n:3">348</div></div><div class="k-what">seconds a night</div><p>was 120</p>' && ok || bad "a 'Name: what' label did not put the name above the number"
  [ "$(grep -o 'class="k-who"' <<<"$shapes" | wc -l)" -eq 1 ] && has "$shapes" '<div class="k-what">tests passing</div>' && ok || bad "a label with no name got one"
  has "$shapes" '<figure class="k-svg k-icon" data-block="svg"><svg viewBox="0 0 10 10">' && ok || bad "svg icon did not mark the drawing small"
  has "$shapes" '<ol class="k-chips">' && ok || bad "a short numbered list was not drawn as chips"
  has "$shapes" '<div class="k-fanin" data-block="fanin"><div class="k-fan-ins"><div class="k-fan-in t-good"><b>note with the order</b></div><div class="k-fan-in"><b>note with no order</b><span>the control</span></div></div>' && ok || bad "fanin did not draw a box for each line that leads somewhere"
  # Two lines: they start a quarter and three quarters of the way down and meet at the middle.
  has "$shapes" '<path d="M0,25.0 L100,50 M0,75.0 L100,50"/>' && has "$shapes" '<div class="k-fan-out"><span>Same first step</span><b>read the logs</b></div>' && ok || bad "fanin did not join its lines at the last row"
  # The path of the source is a footnote on a designed page and stays on top of a plain one.
  has "$shapes" '<footer class="source-bar">' && lacks "$shapes" '<header class="source-bar">' && ok || bad "a designed page kept the path bar on top"
  has "$plain" '<header class="source-bar">' && lacks "$plain" '<footer class="source-bar">' && ok || bad "a plain page lost the path bar on top"
  cat > "$tmp/heading-pipes.md" <<'MD'
# Pipe examples

~~~stats
12 | tests
~~~

## good: Use `a|b` as a label.

## good: Use a \| b as text.

## good: See [A | B](#link-target)

## good: Use `a|b` | The actual heading.
MD
  node "$RENDER" "$tmp/heading-pipes.md" "$tmp/heading-pipes.html" || bad "heading pipes page did not render"
  pipes=$(cat "$tmp/heading-pipes.html")
  has "$pipes" '<h2 id="good-use-ab-as-a-label">good: Use <code>a|b</code> as a label.</h2>' && ok || bad "a code span split the heading"
  has "$pipes" '<h2 id="good-use-a-b-as-text">good: Use a | b as text.</h2>' && ok || bad "an escaped pipe split the heading"
  has "$pipes" '<h2 id="good-see-a-b">good: See <a href="#link-target">A | B</a></h2>' && ok || bad "a pipe in a link split the heading"
  has "$pipes" '<p class="k-tag t-good">Use <code>a|b</code></p>
<h2 id="the-actual-heading">The actual heading.</h2>' && ok || bad "a later plain separator was not used"

  # Counted by hand: 5 tag words and 4 lead words before the drawing; then 9 in the captions,
  # 4 + 5 in the heading, 10 in the stats, 5 in the panel (its drawing's markup is not read),
  # 7 in the list, 16 in the fanin. The tone words are not counted.
  out=$("$BIN" --measure "$tmp/shapes.md" 2>&1); rc=$?
  [ "$rc" -eq 0 ] && [ "$out" = 'page: 65 words, 5 pictures, 9 words before the first one (within budget)' ] && ok || bad "shapes page count: rc=$rc out=$out"

  # 15. The other side of each of those rules. On a designed page: a heading with a "|" and no
  #     tone word, a heading with a tone word and no "|", a label with no name or with one too
  #     long to sit above a number, a list of two items, a list with a long item and a list that
  #     does not start at 1 all stay as written, and a fanin with nothing leading in says so.
  cat > "$tmp/quiet.md" <<'MD'
# Title

```stats
good: 12 | a label with no name
bad: 7 | A name that runs on far too long to sit above: the rest
3 | Index: seconds a night
```

## Retry | backoff, in one heading

## good: only a tone word here

Two items:

1. one
2. two

A long one:

1. first
2. second with words that run well past the thirty-two character limit
3. third

Starts at three:

3. three
4. four
5. five

```fanin
only one line
and where it leads
```
MD
  node "$RENDER" "$tmp/quiet.md" "$tmp/quiet.html" || bad "quiet page did not render"
  quiet=$(sed '/<style>/,/<\/style>/d' "$tmp/quiet.html" 2>/dev/null)
  [ -n "$quiet" ] && lacks "$quiet" 'k-tag' && lacks "$quiet" 'k-eyebrow' && ok || bad "a heading without both a tone word and a | was split"
  has "$quiet" '<h2 id="retry-backoff-in-one-heading">Retry | backoff, in one heading</h2>' && has "$quiet" '<h2 id="good-only-a-tone-word-here">good: only a tone word here</h2>' && ok || bad "a heading was not left as written"
  lacks "$quiet" 'k-who' && has "$quiet" '<div class="k-what">A name that runs on far too long to sit above: the rest</div>' && ok || bad "a label with no short name got one"
  lacks "$quiet" 'k-who' && has "$quiet" '<div class="k-what">Index: seconds a night</div>' && ok || bad "one name too long for its stats block did not leave the block's other labels as written"
  lacks "$quiet" 'k-chips' && has "$quiet" '<ol start="3">' && ok || bad "a list that is not short, one-line and numbered from 1 was drawn as chips"
  lacks "$quiet" 'data-block="fanin"' && ok || bad "a fanin with one line leading in was drawn"
  out=$("$BIN" --measure "$tmp/quiet.md" 2>&1)
  has "$out" 'fanin: needs at least two lines that lead somewhere and a last line for where they lead' && ok || bad "a fanin that could not be drawn was not reported: $out"

  # 16. A page with no block is not a designed page, whatever its headings and lists look like:
  #     the same heading and list that become a tag and chips above stay a heading and a list.
  #     Its markup is written out here in full, so a change to what a plain page gets is a
  #     change to this test.
  printf '# plain: Notes | The title\n\n## bad: Tag | Headline\n\n1. a\n2. b\n3. c\n' > "$tmp/noblock.md"
  node "$RENDER" "$tmp/noblock.md" "$tmp/noblock.html" || bad "no-block page did not render"
  noblock=$(sed '/<style>/,/<\/style>/d' "$tmp/noblock.html" 2>/dev/null)
  has "$noblock" '<title>plain: Notes | The title</title>' && ok || bad "a plain page's title was split"
  [ "$(sed -n '/^<body/,/^<header/p' <<<"$noblock")" = '<body>
<header class="source-bar">' ] && ok || bad "a plain page's body no longer opens with the path bar"
  [ "$(sed -n '/^<main>/,$p' <<<"$noblock")" = '<main>
<h1 id="plain-notes-the-title">plain: Notes | The title</h1>
<h2 id="bad-tag-headline">bad: Tag | Headline</h2>
<ol>
<li>a</li>
<li>b</li>
<li>c</li>
</ol>
</main>
</div>
</body>
</html>' ] && ok || bad "a plain page's markup changed: $(sed -n '/^<main>/,$p' <<<"$noblock")"

  # 17. A panel's first line: a short label stays a small label; a sentence, or a line too long
  #     for a label, is the panel's headline, and then every panel of that block gets one.
  cat > "$tmp/panels.md" <<'EOF'
# Panels

```compare
bad: Before
Slow.
---
After
Fast.
```

```compare
Cache the index, not the query.
It is read forty times a run.
---
warn: Second
Costs one more file.
```

```compare
A first line that runs well past what a small label can hold
Text.
```
EOF
  node "$RENDER" "$tmp/panels.md" "$tmp/panels.html" || bad "panels page did not render"
  panels=$(cat "$tmp/panels.html" 2>/dev/null)
  has "$panels" '<div class="k-panel t-bad"><div class="k-panel-title">Before</div>' && has "$panels" '<div class="k-panel"><div class="k-panel-title">After</div>' \
    && ok || bad "a short first line is no longer a small label"
  has "$panels" '<div class="k-panel"><div class="k-panel-head">Cache the index, not the query.</div>' && ok || bad "a sentence on a panel's first line is not its headline"
  has "$panels" '<div class="k-panel t-warn"><div class="k-panel-head">Second</div>' && ok || bad "the panels of one block do not match: one headline, one label"
  has "$panels" '<div class="k-panel"><div class="k-panel-head">A first line that runs well past what a small label can hold</div>' && ok || bad "a first line too long for a label is not a headline"
  [ "$(grep -o 'class="k-panel-title"' <<<"$panels" | wc -l)" -eq 2 ] && [ "$(grep -o 'class="k-panel-head"' <<<"$panels" | wc -l)" -eq 3 ] \
    && ok || bad "expected two small labels and three headlines across the three blocks"
  # Data parts: check the marks and values together, not just the presence of a stylesheet.
  cat > "$tmp/data.md" <<'MD'
```table
Place | Status | Share
bad: West | good: Kept | 94%
East | Pending | 5%
```

```bars grouped
Stage | Last | Now
Build | 2 | 8
```

```bars stacked
Stage | Work | Wait
Ship | 2 h | 5 h
```

```trend lines
Day | North | South
Mon | 8 | 1
Tue | 2 | 5
```

```range target 0
Loss | -4
None | 0
Interval | 2-4
Estimate | 0 ± 2
```

```meter
Moved | 2/3 | one left
```

```meter
Ready | 97%
```

```meter rank
Place | 3 of 5
```

```timeline
09:12 | Opened | first ticket
plain: 10:00 | Review
```
MD
  node "$RENDER" "$tmp/data.md" "$tmp/data.html" || bad 'data page did not render'
  data=$(cat "$tmp/data.html")
  mark() { has "$data" "$1" && ok || bad "missing rendered data: $1"; }
  mark '<th>Place</th><th>Status</th><th class="k-figs">Share</th>'
  mark '<tr class="t-bad"><td>West</td><td><span class="k-chip t-good">Kept</span></td><td class="k-figs">94%</td>'
  mark 'title="Build, Last: 2"><span class="k-bar-track"><span class="k-bar-fill" style="margin-left:0%;width:25%"'
  mark 'style="flex-grow:71.42857142857143" title="Ship, Wait: 5 h"'
  mark '<span class="k-bar-value">7 h</span>'
  mark 'aria-label="Trend lines: North from 8 to 2; South from 1 to 5"'
  [ "$(grep -oF 'class="k-l-line"' <<<"$data" | wc -l)" -eq 2 ] && ok || bad 'expected two plotted lines'
  mark 'class="k-rg-ref" style="left:50.00%"'
  mark 'class="k-rg-dot" style="left:0.00%"'
  mark 'class="k-rg-dot" style="left:50.00%"'
  mark 'class="k-rg-span k-rg-alone" style="left:75.00%;width:25.00%"'
  mark 'class="k-rg-span" style="left:25.00%;width:50.00%"'
  mark '<small>one left</small>'
  mark '<i class="k-on"></i><i class="k-on"></i><i></i></span>'
  mark 'class="k-bar-fill" style="width:97%"'
  mark '<em>1</em><em>5</em><i style="--p:0.5000"'
  mark '<b>Opened</b><span>first ticket</span></div></li><li class="k-tl t-plain"><span class="k-tl-when">10:00</span>'
  for ext in md html; do
    sizes=$(node -e 'const m=require(process.argv[1]).measureFile(process.argv[2]); console.log(m.figures,m.maxCols,m.maxRows)' "$RENDER" "$tmp/data.$ext")
    [ "$sizes" = '8 3 2' ] && ok || bad "data.$ext pictures, columns, rows: $sizes"
  done
  out=$(node "$RENDER" --measure "$tmp/data.md")
  has "$out" '(within budget)' && ok || bad "valid data: $out"

  for dims in '5 12' '6 12' '5 13'; do
    read -r cols rows <<<"$dims"
    { printf '```table\n'; for ((i=0;i<=rows;i++)); do
      printf 'v'; for ((j=1;j<cols;j++)); do printf ' | v'; done; printf '\n'; done; printf '```\n'; } > "$tmp/grid.md"
    out=$(node "$RENDER" --measure "$tmp/grid.md")
    case $dims in
      '5 12') [ "$out" = 'page: 65 words, 0 pictures, 0 words before the first one (within budget)' ] && ok || bad "table at limit: $out" ;;
      '6 12') has "$out" 'a table has 6 columns (limit 5)' && ok || bad "wide table: $out" ;;
      '5 13') has "$out" 'a table has 13 rows (limit 12)' && ok || bad "long table: $out" ;;
    esac
  done

  cat > "$tmp/nested-data.md" <<'MD'
```fold Details
~~~range
Hidden | 2
~~~
```

```compare
Today
~~~meter
Done | 4/5
~~~
---
Tomorrow
~~~table
Key | Value
Next | 5
~~~
```
MD
  node "$RENDER" "$tmp/nested-data.md" "$tmp/nested-data.html" || bad 'nested data did not render'
  data=$(cat "$tmp/nested-data.html")
  mark 'data-block="range"'; mark 'data-block="meter"'; mark 'data-block="table"'
  for ext in md html; do
    sizes=$(node -e 'const m=require(process.argv[1]).measureFile(process.argv[2]); console.log(m.figures,m.maxCols,m.maxRows)' "$RENDER" "$tmp/nested-data.$ext")
    # The compare and its meter are visible pictures; the folded range is not.
    [ "$sizes" = '2 2 1' ] && ok || bad "nested-data.$ext visible pictures, columns, rows: $sizes"
  done

  data_problem() {
    local fence=$1 out; shift
    printf '```%s\n' "$fence" > "$tmp/invalid-data.md"
    printf '%s\n' "$@" '```' >> "$tmp/invalid-data.md"
    out=$(node "$RENDER" --measure "$tmp/invalid-data.md")
    has "$out" "over: ${fence%% *}:" && ok || bad "$fence [$*]: expected diagnostic; $out"
  }
  data_problem table 'A | B'
  data_problem 'bars grouped' 'Stage | A | B' 'Build | unknown | 4'
  data_problem 'bars stacked' 'Stage | A | B' 'Build | 2 | unknown'
  data_problem 'trend lines' 'Day | A | B' 'Mon | 1 | unknown' 'Tue | 2 | 3'
  for fence in 'bars grouped' 'bars stacked' 'trend lines'; do
    data_problem "$fence" 'Day | A | B' 'Mon | 1 | 2 | 99' 'Tue | 3 | 4'
  done
  data_problem range 'Estimate | unknown'
  data_problem range 'Estimate | 1 | missing note'
  data_problem meter 'Done | 3 of 0'
  data_problem 'meter rank' 'Place | 6 of 5'
  data_problem meter 'Done | 2/3 | note | missing detail'
  data_problem timeline 'Mon | Start | note | missing detail' 'Tue | Stop'
  data_problem timeline 'Mon | Start' 'Tue'
  data_problem range 'Estimate | 9 (2 to 4)'
  data_problem meter 'Done | 2 of 3 of 4'
  data_problem 'meter rank' 'Place | 0 of 5'

  printf '```bars\nOnly | 2\n```\n' > "$tmp/one-bar.md"
  node "$RENDER" "$tmp/one-bar.md" "$tmp/one-bar.html"
  for ext in md html; do
    figures=$(node -e 'console.log(require(process.argv[1]).measureFile(process.argv[2]).figures)' "$RENDER" "$tmp/one-bar.$ext")
    [ "$figures" = 1 ] && ok || bad "plain bar counted twice in $ext: $figures"
  done
  printf '```bars grouped\nWhat | Before | After\nChange | -4 | 8\nNone | 0 | 0\n```\n' > "$tmp/signed-bars.md"
  node "$RENDER" "$tmp/signed-bars.md" "$tmp/signed-bars.html"
  data=$(cat "$tmp/signed-bars.html")
  mark 'class="k-bar-fill k-negative" style="margin-left:0%;width:33.33333333333333%"'
  mark 'width:0%'
  mark '<summary>Chart data</summary>'

  node - "$RENDER" "$tmp" <<'JS'
const assert = require('node:assert/strict');
const fs = require('node:fs');
const r = require(process.argv[2]);
const file = process.argv[3] + '/edge.md';
function draw(text) { fs.writeFileSync(file, text); return r.renderPage(file, 'file://'); }
function block(kind, rows) { return '```' + kind + '\n' + rows + '\n```\n'; }
let page = draw(block('bars stacked', 'Stage | A | B\nWait | 1 h | 30 min'));
assert.ok(page.page.problems.some(p => p.includes('different units')));
assert.equal(page.page.figures, 0);
page = draw(block('bars stacked', 'Stage | A | B\nWork | 1e3 | 2'));
assert.ok(page.html.includes('>1,002</span>'));
page = draw(block('bars stacked', 'Stage | A | B\nWork | 0.25 | 0.25'));
assert.equal((page.html.match(/flex-grow:50"/g) || []).length, 2);
page = draw(block('range', 'Size | 1k-2k'));
assert.ok(!page.html.includes('>−') && !page.html.includes('>-'));
assert.equal(page.page.problems.length, 0);
page = draw(block('range', 'A | 1000000000000\nB | 1000000000001'));
assert.ok(!/NaN%|Infinity%/.test(page.html));
const positions = [...page.html.matchAll(/k-rg-dot" style="left:([^";]+)/g)].map(m => m[1]);
assert.equal(new Set(positions).size, 2);
page = draw(block('trend lines', 'Dose (mg) | A | B\n5 | 12 | 14\n10 | 18 | 17'));
assert.ok(page.html.includes('<th>Dose (mg)</th>'));
page = draw(block('timeline', '09:00 | Review\nplain: 10:00 | Review'));
assert.ok(page.html.includes('>Planned: </span>Review'));
page = draw(block('fold Evidence', '~~~bars grouped\nStage | A | B\nWork | 1 | 2\n~~~\n~~~range\nDelay | 4\n~~~'));
assert.equal(page.page.figures, 0);
assert.equal(r.measureHtml(page.html).figures, 0);
assert.equal(r.measureHtml(page.html).words, 0);
console.log('numeric, accessible labels and nested disclosures: 8 cases passed');
const graph = 'flowchart TD\nA[Review <draft>] --> B\nA -> C\nB -> C';
page = draw(block('graph', graph));
assert.deepEqual(page.page.problems, []);
assert.equal((page.html.match(/<rect /g) || []).length, 3);
assert.equal((page.html.match(/<polygon /g) || []).length, 3);
assert.ok(page.html.includes('Review &lt;draft&gt;'));
function pictures(result, n) {
  assert.equal(result.page.figures, n);
  assert.equal(r.measureHtml(result.html).figures, n);
}
pictures(page, 1);
for (const source of ['A -> A', 'A -> B\nB -> A', 'A -> B\n<script>',
  Array.from({length:12},(_,i)=>`N${i} -> N${i+1}`).join('\n'),
  Array.from({length:19},(_,i)=>`A${i%5} -> B${Math.floor(i/5)}`).join('\n')]) {
  page = draw(block('graph', source));
  assert.ok(page.page.problems[0].startsWith('graph:'));
  assert.ok(page.html.includes(source.replaceAll('<','&lt;').replaceAll('>','&gt;')));
  pictures(page, 0);
}
const img = 'screen shot.svg', audio = process.argv[3] + '/demo.wav';
fs.writeFileSync(process.argv[3]+'/'+img, '<svg xmlns="http://www.w3.org/2000/svg"/>');
fs.writeFileSync(audio, '');
const images = img+' | **Before** <script>', link = audio+' | Hear playback';
fs.writeFileSync(file, block('media', images+'\n'+link));
page = r.renderPage(file,'file://wsl.localhost/Linux');
assert.deepEqual(page.page.problems, []);
assert.ok(page.html.includes('src="file://wsl.localhost/Linux'+process.argv[3]+'/screen%20shot.svg"'));
assert.ok(page.html.includes('alt="Before &lt;script&gt;" loading="lazy"'));
assert.ok(page.html.includes('<strong>Before</strong> &lt;script&gt;'));
assert.ok(page.html.includes('href="file://wsl.localhost/Linux'+audio+'">Hear playback</a>'));
assert.ok(!/<(?:script|video|audio)\b/.test(page.html));
assert.ok(page.html.includes(`content="default-src 'none'; img-src data: file:; style-src 'unsafe-inline'"`));
assert.equal(page.page.words, 4);
pictures(page, 1);
pictures(draw(block('media', link)), 0);
page = draw(block('media', link) + '\n' + 'word '.repeat(62));
assert.equal(page.page.lead, 64);
assert.equal(r.measureHtml(page.html).lead, 64);
assert.ok(!r.verdict(page.page).ok);
page = draw(block('compare', 'Panel\n~~~graph\nA -> B\nB -> C\n~~~\n~~~media\n' + link + '\n~~~'));
assert.equal(page.page.words, 3);
assert.equal(r.measureHtml(page.html).words, 3);
const longId = 'A'.repeat(73);
page = draw(block('graph', `${longId}[Start] -> B\n${longId} -> C`));
assert.deepEqual(page.page.problems, []);
pictures(page, 1);
assert.ok(page.html.includes('tabindex="0" role="region"'));
page = draw(block('graph', `A[${'x'.repeat(73)}] -> B`));
assert.ok(page.page.problems.some(p => p.includes('72 characters')));
console.log('graph/media: rendering, fallback, local paths, CSP, nesting and lead accounting passed');
pictures(draw(block('fold Proof','~~~graph\n'+graph+'\n~~~\n~~~media\n'+images+'\n~~~')), 0);
pictures(draw(block('compare','Panel\n~~~graph\n'+graph+'\n~~~\n~~~media\n'+images+'\n~~~')), 3);
for (const row of ['https://site/image.png','//site/image.png','data:image/png','javascript:alert(1)','missing.png','wrong.pdf','no caption']) {
  page = draw(block('media', images+'\n'+row+(row==='no caption'?'':' | Example')));
  assert.ok(page.page.problems[0].startsWith('media:'));
  assert.ok(page.html.includes('<pre data-lang="media"><code>'+row));
  pictures(page, 1);
}
JS
  rc=$?
  [ "$rc" -eq 0 ] && ok || bad 'numeric, accessible labels or nested disclosure regression'
fi

if [ "$fail" -eq 0 ]; then
  echo "ok — deliverable-blocks: $pass passed, $fail failed"
else
  echo "FAIL — deliverable-blocks: $pass passed, $fail failed" >&2
  exit 1
fi
