# Architecture Decision Records

An ADR records **why** a choice was made, so it can be revisited later
with the original reasoning in hand - not to freeze it.

## Process (MADR-lite)

Each ADR is one file, `adr-NNNN-short-name.md`, containing:

- **Status**: `accepted` (or `superseded by adr-NNNN`).
- **Date**: the decision date.
- **Context**: the forces at play.
- **Options considered**: with explicit trade-offs, including the
  rejected ones and why.
- **Decision**: the chosen option.
- **Consequences**: including the negatives - every decision has some.

## Rules

- In an instantiated repository, accepted ADRs are **never edited**:
  a reversal is a new ADR that references and supersedes the old
  one. The template is the exception: it may edit its own ADRs,
  accepted ones included, so they follow the code and projects
  instantiated from the template never inherit dead paths. The
  authorization is the template's alone - every instantiation
  freezes its ADRs (owner's arbitration of 2026-11-27).
- Superseded ADRs flip their status to `superseded by adr-NNNN` and
  stay in the repository; ADR numbers are never reused. A removal
  would open a series gap the adr-sequence gate fails on (issue
  #21): the gate is the newer rule, it wins.
- **Numbering** (docs/rules.md, by repository role): the template's own
  decisions number `0001`-`0099` (currently 0001-0026; the draft
  rows below name the drafts). A project
  instantiated from this template commits only its own,
  project-specific decisions, numbered from `0100` upward, so a
  template update can add new template decisions without ever
  colliding with the project's.
- ADRs are constitutional files: agents may **draft** a new ADR inside
  a pull request, but only the human owner accepts it. Draft status is
  explicit at the top of the file.
- "ADR-worthy" changes are on the strict escalation list
  (`docs/protocol.md`).
- The ADRs are **language- and tool-agnostic**: they record the ideas.
  The concrete tools of an instance (its language, linter, type
  checker, test runner) apply the ideas; the template's own Python
  tools are the worked example.

## Index

| ADR      | Decision                                                      |
| -------- | ------------------------------------------------------------- |
| [0001](adr-0001-toolchain-and-tooling.md) | Toolchain and repository tooling: stable standards, committed lockfile, delegated maintenance, one CLI driver package |
| [0002](adr-0002-architecture-and-style.md) | Onion data-first architecture; data and functions over OOP; readability-first style |
| [0003](adr-0003-typing-logging-and-apis.md) | Precise typing with one reference checker; structured logging as executable comments; REST with best practices |
| [0004](adr-0004-quality-and-security-gates.md) | Quality gates, security gates, anti-complacency tests |
| [0005](adr-0005-branch-model-and-worklog.md) | Branch model main/daily/work; criteria-checked merge and body-update paths, branches never diverge; per-record worklog |
| [0006](adr-0006-agent-protocol.md) | Two-agent protocol with isolated per-commit local review, GitHub-only contact channel, no work budgets (amended 2026-12-09), runtime permissions, active CI wait |
| [0007](adr-0007-unattended-loop.md) | The unified unattended loop: one fresh headless session per item, control-issue directives, the pipeline on every reference, claims first, recovery, anti-spin (amended 2026-12-09) |
| [0008](adr-0008-agent-era-engineering-rules.md) | Agent-era engineering rules: token economics, typing/abstraction and test doctrine, durable-data doctrine, review allocation, the unattended loop (amended 2026-12-09) |
| [0009](adr-0009-no-releases.md) | No release machinery: builds are commit SHAs, external milestones are plain git tags (superseded by 0018 on the template clause) |
| [0010](adr-0010-platform-freeze-and-pin.md) | Platform registry, shared-domain freeze and the pin-sync auto-merge class |
| [0011](adr-0011-adr-admission-and-draft-week.md) | ADR admission test and the seven-day draft window with reviewer usage verdict |
| [0012](adr-0012-gates-manifest.md) | Gate activation manifest (gates.yaml), gate catalog, shared data formats, per-environment flavors |
| [0013](adr-0013-dependabot.md) | Dependabot owns dependency maintenance: native, config in-seed, no org grant |
| [0014](adr-0014-vibe-runtime-profile.md) | The Vibe runtime profile as template data: role-named model presets with prices, split review routing, read-only reviewer agent |
| [0015](adr-0015-attended-day-loop.md) | Attended day loop: one day-control issue, one session per authorized reference, membership-gated, stop command (superseded by 0007 - the unified loop) |
| [0016](adr-0016-fast-forward-integration.md) | Fast-forward integration and the coverage-proven main sync: ff-only landings, declared review walks, the sync coverage gate, protection verification |
| [0017](adr-0017-depends-on-triage-gate.md) | The `Depends on: #N` rule in the triage gate: fail-closed dependency triage |
| [0018](adr-0018-published-tooling-package.md) | The published tooling package: sync-by-bump instances, the single CLI `gabarit`, semver, tag-only trusted publishing |
| [0019](adr-0019-infrastructure-failure-retry.md) | One automatic retry when a session dies of a provider-side failure (draft; flag `GABARIT_INFRA_RETRY`, default off) |
| [0020](adr-0020-instance-pool.md) | The instance pool: one agent across the sibling instances, loop-pool (draft; flag `GABARIT_POOL`, default off; amended 2026-12-09) |
| [0021](adr-0021-incremental-review.md) | The incremental review walk: checkpoint by SHA, fail-fast on any finding, uncapped fix cycles (draft; flag `GABARIT_INCREMENTAL_REVIEW`, default off; amended 2026-12-09) |
| [0022](adr-0022-rebase-first.md) | Rebase-first: the review refuses a stale base before any session (draft; flag `GABARIT_REBASE_FIRST`, default off) |
| [0023](adr-0023-control-issue-recycling.md) | Control-issue recycling: the loop closes a stale-dated control issue and creates the day's dated one; references never carry over (draft; opened 2026-12-08; amended 2026-12-09) |
| [0024](adr-0024-disposable-control-issue.md) | The disposable control issue: re-resolved on every pass, retired by stop; the loop runs until killed on the machine (draft; opened 2026-12-08; amended 2026-12-09) |
| [0025](adr-0025-commit-consolidation.md) | Commit consolidation: the pipeline's rework session re-carves a pull request into coherent, incremental sets before the per-commit review, uncapped (draft; opened 2026-12-08; amended 2026-12-09) |
| [0026](adr-0026-single-severity-review.md) | Single-severity review: findings are errors, the checklist is the closed rule set, the public record is the reviewer's memory, no human in the loop (draft; opened 2026-12-09) |
| [0027](adr-0027-development-roles-and-loop.md) | Orthogonal agent roles, crafts, passes and model profiles; acceptance-first evidence loop; portable specialist prompts not yet driver-wired (draft; opened 2026-12-23) |
| [0028](adr-0028-flash-everywhere-except-mechanical.md) | Mistral 5 Flash on every role except mechanical; A8 family diversity suspended with REVIEWER_MODEL as escape hatch; approval policy moved to user config (draft; opened 2027-01-01) |
