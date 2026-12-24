# Provenance

House-written for hov-stack (2026-11-17, hov-stack#683), under the root `LICENSE`, except
two sentences under **Building from a design**, which are quoted from
https://github.com/jakubkrehel/skills `skills/build-design/SKILL.md` at commit
6c2120103600407a1a9986afd834e73144ef8998 (MIT, Jakub Krehel; `LICENSE-jakubkrehel` is that
repo's licence):

- "A screenshot or exported image has no values to read. Sizes are ratios to the capture, so
  state the scale you assumed and treat every measurement as an estimate." (upstream line 18,
  verbatim; its third sentence, "Ask for the Figma link when one exists", became "say in the
  reply that the Figma file, if there is one, would replace every estimate", so the build is
  not held up by a question).
- "From an image they are estimates at the scale you stated." (upstream line 22, verbatim).

Those lines are the port that the build-design vet's EXTRACT verdict named
(`docs/vets/2026-11-17-build-design-harness-vet.md`, section 4). They produced its only gain:
replies called image-read values estimates in 8 of 8 runs against the pack's 1 of 8. The
sentence after them ("matches" and "exact" are for values read from a Figma file; say the build
was not compared unless both were rendered) is house-written, against that vet's R5 finding:
model-invoked build-design labelled planted values "Matches" when the build differed.

The mapping paragraph after them (only the theme's defined steps in code, the estimate in the
reply) is house-written too. It was revised once, after round 1 of the fixture below built
off-scale sizes in 3 of 4 billing pages; the fixture README holds the diff.

**A showpiece figure** (2026-12-24) is house-written. Its first rule, that the object is the
explanation, is the idea of https://github.com/dzhng/skills `isometric-motion` in our words; none of
that skill's text or code is here. The rest is what fresh readers said about two machines built from
the same brief, one with that skill and one without: four of four preferred the one without it, for
its large headline, plain status line and lit parts, and named its crowding and its unrecognisable
agents as its faults.

Tried the same day on two other products, one build each with this section and one without, two
blind readers per pair: the figures built with it were clearer in 4 of 4 readings and picked for the
page in 3 of 4, and less well finished in 3 of 4 (one tie). The line about every frame holding up as
a still, and the one about the product being the part that helps, answer the faults they named and
were added after that trial, so they are untested.

**Why this skill is model-invoked.** Every design skill in the pack is slash-only, so a plain
"build this design" or "review this page" request loaded none of them (16 of 16 runs in the
build-design vet). The operator approved one model-invoked entry point on 2026-11-17, as an
exception to the pack's invoke-only route for vendored snapshots. This skill holds no
third-party rules beyond the two sentences above: it reads the slash-only skills by path, as
`interface-review` §7 already does, and those skills keep `disable-model-invocation: true`.

The fixture and its result: `harness/vet-fixtures/ui-design-2026-11/` and
`docs/vets/2026-11-17-ui-design-entry.md`.
