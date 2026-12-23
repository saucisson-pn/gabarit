
---
name: Task
about: One unit of agent work - acceptance criteria are mandatory
labels: []
---

## Context

What problem does this task solve, and for whom? Link the related
discussion, incident, or ADR if any.

## Acceptance criteria

<!-- Mandatory: an issue without criteria is blocked at triage
     (docs/protocol.md) and cannot enter the loop. -->

- [ ] Criterion 1 - observable, checkable, binary
- [ ] Criterion 2

## Risk and craft triggers

List the applicable crafts from `docs/development-loop.md`: architecture,
test and quality, cybersecurity, performance, operability, documentation
and research. For each trigger, name the planned design or validation pass;
record `not applicable` with a reason when a craft is not triggered.
Security and constitutional decisions remain `needs-human`.

## Acceptance evidence plan

For each criterion, name the existing or proposed observable seam, the
acceptance test or review, and the expected evidence artifact. A seam does
not have to be a new public interface. Behavior changes plan an
expected-red test before implementation; unexecuted checks stay `not run`.

## Depends on

Optional: items this task cannot land before, one per line,
machine-readable, exactly this shape (the triage gate parses it;
an open dependency parks the issue):

`Depends on: #12`

## Out of scope

What this task explicitly does **not** cover.

## Constraints

Any rule from `docs/rules.md`, ADRs, or the escalation list that
applies to this work.
