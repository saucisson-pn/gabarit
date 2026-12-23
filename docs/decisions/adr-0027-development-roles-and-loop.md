# ADR-0027: Development roles, crafts, and the evidence loop

- Status: draft (draft window per ADR-0011; opened 2026-12-23)
- Reversal cost: medium - the taxonomy crosses the constitution, the
  issue and pull request templates, session instructions, portable
  prompts, and any later driver registry; reversal means reverting those
  records together rather than deleting one document.
- Authorization on record: owner directive of 2026-12-23 (project chat),
  captured in issue #226: distinguish development roles and crafts, make
  the development loop explicit, start from acceptance tests and their
  observable interfaces,
  and cover test, cybersecurity, and performance without multiplying
  model configurations.

## Context

The protocol has two agent roles, but an issue can simultaneously raise
architecture, test, security, performance, and operability concerns.
Treating each concern as a new agent role would duplicate authority and
blur the developer/reviewer boundary. Treating each concern as a mandatory
design-plus-validation ceremony would add cost even when the risk is absent.

The current templates request generic testing evidence but do not require
a criterion-to-evidence map or record which craft produced it. AGENTS.md
also tells the developer to launch review and merge its own pull request,
while docs/protocol.md assigns those acts to the reviewing side and the
merge driver. The short constitution therefore contradicts the full one.

## Options considered

1. One agent role, model preset, design pass, and validation pass per
   craft: rejected - role explosion, duplicated authority, avoidable
   model cost, and ceremonies without a risk trigger.
2. One monolithic driver implementing every craft: rejected - a large
   behavioral change that cannot be reviewed safely with the portable
   documentation alone.
3. Orthogonal agent roles, crafts, passes, and model profiles, with an
   issue-to-evidence loop and portable prompts: chosen - specialization
   changes the prompt and evidence, not the authority boundary.

## Decision

- Preserve two agent roles: developer and reviewer. The human retains
  intent, arbitration, `needs-human`, and `main`; drivers orchestrate and
  rework alone performs history surgery.
- Define the craft catalog in `docs/development-loop.md`: architecture,
  test and quality, cybersecurity, performance, operability, and
  documentation and research. Each craft declares triggers, design
  outputs, and validation evidence.
- Run the loop from intent to acceptance criteria, observable seams,
  expected-red acceptance tests, incremental implementation, exact-head
  evidence, independent review, and rework routed to the responsible
  stage. An observable seam need not be a new public interface.
- Trigger design and validation by risk. A craft without a trigger needs
  no ceremony; a triggered pass that did not execute is `not run`.
- Record craft, agent role, prompt, model profile, inputs, outputs,
  evidence, head SHA, and status for every pass. Every acceptance
  criterion maps to evidence on the exact head.
- Select model profiles independently from crafts under ADR-0014. No new
  preset is required by adding a craft; consequential review keeps the
  different-model-family rule.
- Align AGENTS.md with docs/protocol.md: the developer stops at a green
  head, and the pipeline owns review, rework, and the merge into `daily`.
- Require craft and evidence mapping in the issue template, pull request
  template, and developer session prompt.
- Ship the first specialist prompts as portable Markdown only. This
  change does not alter driver code or register and execute them.

## Consequences

- Specialization no longer implies a new role or model configuration.
- Acceptance criteria become executable evidence rather than a checklist
  of intentions, and missing validation stays visible.
- The AGENTS.md merge contradiction is removed in favor of the existing
  full protocol.
- Negative: templates and pass records add documentation work. The
  risk-based triggers and `not applicable` reason limit that overhead.
- Negative: portable prompts are inert until a later driver change. This
  pull request must not claim that specialist passes already run.
- ADR-0011 acceptance remains unavailable: there are no driver code
  anchors for a `respected-in-code` verdict yet. A later integration pull
  request must supply them, or an explicit enforceable negative decision
  must be recorded.
