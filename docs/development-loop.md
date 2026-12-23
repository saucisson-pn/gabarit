# Development roles, crafts, and evidence loop

Status: proposed with ADR-0027 (draft, opened 2026-12-23).

This document assigns responsibilities inside the existing protocol. It
does not add a driver, change model routing, or make the portable prompts
executable. Driver integration is a separate change.

## Four orthogonal concepts

| Concept | Question it answers | Examples |
| --- | --- | --- |
| Agent role | Who may act or judge? | Developer, reviewer |
| Craft | Which discipline examines the work? | Architecture, test, security, performance |
| Pass | What activity produces evidence? | Design, red test, implementation, validation, review |
| Model profile | Which model and thinking settings run a pass? | A preset selected under ADR-0014 |

A craft never creates an agent role or a model preset by itself. A
specialist prompt can run in the developer or reviewer role. Model
selection remains a separate decision, including the different-family
rule for consequential review.

## Responsibility boundaries

- The human owns intent, acceptance arbitration, `needs-human`
  decisions, and merges to `main`. Human arbitration stays outside the
  agent review cycle.
- The developer frames, designs, writes acceptance tests, implements,
  and runs local validation. The developer opens the pull request and
  stops at a green head.
- The reviewer validates independently and reports findings. The
  reviewer never edits, answers its own findings, or merges.
- The loop, pipeline, rework session, and merge driver orchestrate.
  They are not additional crafts or agent roles. Rework remains the
  only history-surgery session.

## Craft catalog

| Craft | Trigger | Design output | Validation evidence |
| --- | --- | --- | --- |
| Architecture | Contract, boundary, data, or public interface change | Options, contract, compatibility constraints, ADR when required | Consumer tests, compatibility checks, architecture review |
| Test and quality | Every behavior change | Acceptance matrix, observable seams, nominal and failure cases | Collected red then green tests, required quality gates, test review |
| Cybersecurity | Identity, secrets, trust boundaries, untrusted input, exposure, or dependency risk | Assets, threat model, abuse cases, escalations | Security gates, abuse tests, independent security review |
| Performance | Hot path, latency, throughput, memory, or cost risk | Workload, baseline, metrics, environment, benchmark protocol | Reproducible raw results on the exact head and benchmark review |
| Operability | Deployment, configuration, migration, logging, or recovery change | Failure modes, observability, rollback and recovery plan | Smoke test, failure injection, restore drill, log inspection |
| Documentation and research | User-facing behavior, operational guidance, or external facts | Audience, scope, and source plan | Checked links, commands and examples, dated sources, document review |

Design and validation passes are risk-based. A craft does not require a
ceremony when its trigger is absent. When a trigger is present, the
issue records the planned pass or explains why it is not applicable.
Security approval and constitutional decisions remain human decisions.

## Issue-to-evidence loop

1. Frame intent. Read the issue, its acceptance criteria, constraints,
   and existing contracts. If intent or criteria are missing or
   ambiguous, stop for human arbitration instead of inventing them.
2. Design the observation points. Map every criterion to an existing or
   proposed observable seam and to the crafts triggered by the risk.
   An acceptance test needs an observable seam, not necessarily a new
   public interface.
3. Write acceptance tests first. Cover nominal, boundary, and failure
   behavior where applicable. Run them against the unimplemented
   contract and record the expected red result.
4. Implement incrementally. Make the smallest coherent changes that
   turn the acceptance tests green, with ordinary sequential commits.
5. Validate the exact head. Run local gates and CI, then the triggered
   craft validations. Record commands, raw artifacts, and the head SHA.
6. Review independently. The pipeline runs the per-commit walk and the
   composition pass. Developer-run checks are evidence, not independent
   review.
7. Route rework to the responsible stage. A finding about intent returns
   to framing, a contract finding to design, a missing case to test
   design, an implementation finding to implementation, and an evidence
   finding to validation.
8. Land only through the existing merge criteria. The merge driver
   advances `daily` only when those criteria and their declared
   exceptions are satisfied; the human merges `main`.

## Pass record and evidence matrix

Every design, validation, or review pass records: identifier, craft,
agent role, prompt, model profile, trigger, inputs, outputs, evidence,
exact head SHA, and status. A pass that did not execute is `not run`,
never `passed`. `not applicable` requires a reason.

The pull request maps every acceptance criterion to its observable
seam, executing test or review, evidence artifact, exact head SHA, and
result. Missing evidence remains visible; prose alone cannot convert an
unexecuted check into a pass.

## Portable prompt boundary

The initial prompts cover architecture, test design and review,
security design and review, and performance design and review. They are
portable instructions, not registered driver steps. Operability and
documentation use the same record and evidence rules when triggered.

A later driver PR must register the selected prompts, pass their frozen
inputs, store their outputs, and cite the code anchors required by
ADR-0011 before ADR-0027 can be accepted.
