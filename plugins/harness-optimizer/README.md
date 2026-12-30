# Harness Optimizer

Find out why Claude Code keeps hitting the same problem in a project. You can
ask for a diagnosis only, or authorize a repair. Separate investigators look
for evidence, and reviewers challenge the diagnosis, proposed changes and result.

No private harness is required. The plugin uses Claude Code's tools and
permissions; compatibility with other runtimes is untested.

## Install and run

[House of Vibe marketplace instructions](https://github.com/StartupBros-com/hov-stack#the-plugins)
cover installation of `harness-optimizer`. If you already have the plugin,
there's no second install. Start a new Claude Code session and type:

```text
/harness-optimizer:harness-optimizer
```

You can give it a scope, such as “investigate recurring tooling friction in this
repository.” It does not start optimization automatically. Investigators and
reviewers use model tokens; the documented attempt bounds are not a spending cap.
Existing permissions and any specialist-specific approval requirements still apply.

### Examples

- `/harness-optimizer:harness-optimizer Check this repo for conflicting build instructions. Report only.`
- `/harness-optimizer:harness-optimizer Find out why this test command keeps asking for permission. Don't change permissions.`
- `/harness-optimizer:harness-optimizer Investigate the two CLI failures I pasted. Propose one fix and a way to test it.`

## Privacy

Harness Optimizer gives Claude Code instructions and two agent roles. It runs
only when you ask. Claude can read project files, settings, notes and error
reports within the scope you choose. Those can include names, file paths and
other personal information. Leave secrets out of examples and logs.

The plugin has no House of Vibe service that receives or keeps your work.
Claude passes relevant evidence to read-only investigators and reviewers.
Read-only limits what they can change, not what they can see. Your Claude
account and provider settings govern processing and retention. See
[Anthropic's privacy policy](https://www.anthropic.com/legal/privacy).
If you use another tool to check a fix or open a pull request, that tool can
send the relevant data to its own service. For example, [GitHub's privacy
statement](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement)
applies to content you send to GitHub.

Local reports and edits stay where you save them until you remove them.
Uninstalling the plugin doesn't delete those files or undo commits. For
help, [open an issue](https://github.com/StartupBros-com/hov-stack/issues)
without private logs. [Report security problems privately](https://github.com/StartupBros-com/hov-stack/security/policy).

## Coordination and optional integrations

The plugin includes no hooks, settings, MCP servers or dependency installers.
It can make lasting changes to project files when you authorize a repair.
Installing it doesn't schedule maintenance or activate proposed changes.

The [skill](skills/harness-optimizer/SKILL.md) investigates before selecting repairs.
Explicit scope and lane selection win; otherwise it uses the unambiguous current
project or established operator scope. Outside either, it asks one scope question.
A home directory or tool installation does not imply global scope. Papercut-only
selects `friction`, not a broad audit.

Without explicit lane selection, account for all six evidence lanes: `friction`,
`memory`, `instructions`, `context`, `permissions` and `tooling`. Each selected,
authorized, accessible lane gets a dedicated investigator in fresh read-only contexts
using Read/Glob/Grep. All lanes can use supplied evidence without private
infrastructure. Excluded, absent, unauthorized and inaccessible sources remain
visible; source absence, dispatch unavailability and launched failures are distinct,
not successful empty investigations. Missing dispatch is not replaced by a solo
coordinator investigation.

[Lane discovery](skills/harness-optimizer/references/discovery.md) starts with the
smallest sufficient authorized batch to test a claim and plausible refutation, using
supplied authoritative sources first. The default bounds of 20 named files or 100
event records per lane (not additive) are ceilings, not targets, with a latest-seven-days
friction window and smaller specialist limits taking precedence. Declare sampling
and omissions first. Collect
all launched terminal results or explicit failures/unavailability before central
deduplication of origin events, then causes by mechanism and repair boundary.
Cross-lane echoes of one event are not independent recurrence. Attach findings to
existing work; rank importance separately from readiness. Keep higher-priority
blocked work and known pending/declined decisions visible while independent ready
work continues.

The separate budgets are at most six investigator launches, at most three causal
families selected for repair (or the operator's smaller limit), and 18 reviewer
attempts across diagnosis, proposed application and outcome. Failed launches count;
no same-batch investigator redispatch or replenishment. Each investigator returns
zero to three candidates. The combined 24 discovery-plus-review attempts are
not a total model-call or billing ceiling: coordinator turns, tool use and authorized
specialist work are separate. These are prompt-defined bounds, not hard runtime
limits. Batch selection is provisional until diagnosis objections are reconciled;
review the batch, not each lane. Inspected no-useful-increment evidence still gets
applicable diagnosis review; no inspectable evidence makes it inapplicable, not passed.

Use supported public operations and bundled collectors for routine collection.
Only when those cannot answer a named scoped hypothesis may the coordinator write
a temporary diagnostic script, after declaring its question, bounded inputs,
expected output and limits. It cannot expand sources, retry refused operations,
reimplement restricted specialists or replace orchestration. Repeated useful
collectors are separately tested helper candidates, not automatic additions.

[Bounded checkpoints](skills/harness-optimizer/references/checkpoints.md) retain
fresh read-only reviewers, exact revision-bound evidence and one changed-evidence
follow-up per stage. Reviewers consume evidence and never authorize writes. Direct
invocation requirements and patch-specific post-preview consent still apply.
No new scheduler, persistent ledger, orchestration engine or automatic installation
is introduced. These instructions are not hard security enforcement; the host's
effective permissions and real component-specific human consent remain authoritative.

[Operation compatibility](skills/harness-optimizer/references/integrations.md)
records inspected source identities separately from runtime support. No real
specialist version is runtime-tested here. User-only specialists receive
concrete handoffs; uninspected or contradictory application contracts remain
unsupported. Missing optional plugins do not prevent ordinary authorized
repository repairs, and the coordinator installs no replacements. Existing
specialists, private host configuration and standalone commands are unchanged.
The historical source table includes local definitions from a private construction
repository; those provenance links are not public installation sources or required
dependencies. Always inspect the installation actually selected on your host.

Fixture scenarios cover all ten acceptance examples and distinguish operator
corrections, execution friction and generated investigation evidence. Their
inventory is structural coverage, not evidence that an agent passed them.

## Evidence boundaries

- **Deterministic structural/grader tests** check packaging, relocation, bounded
  discovery contracts and planted negative controls without provider calls. They
  establish neither model compliance nor native dispatch. Ordinary unittest
  discovery and the repository's bounded offline wrapper do not run live fixtures.
- **Real-model JSON adapter runs** observe model behavior within the supplied test
  API, not native agent lifecycle or installed specialist compatibility.
- **Actual native fixture runs** must observe session-only plugin loading, native
  investigator/reviewer dispatch, collection ordering, fixture reads/edits and
  checks at the final package digest. Unit tests and planted event streams are
  not live native passes.
- **Live specialist evidence** applies only to the exact installed version and
  operation actually exercised with its direct-invocation and consent requirements.
  None is established here.
- **Field evidence** needs equivalent scope, population, enabled checks, sampling,
  outcome definition and relevant window/exposure before a before/after reduction
  can support a repair-benefit claim. Otherwise report separate observations or a
  demonstrated comparable subset; removing checks is lost coverage, not benefit.
  Fixture success is not a field comparison.

For the offline checks, opt-in model tests, historical results and their limits,
see the [contributor guide](https://github.com/StartupBros-com/hov-stack/blob/main/tests/plugins/harness-optimizer/README.md).
These tests don't establish how much time or money the plugin will save in your project.
