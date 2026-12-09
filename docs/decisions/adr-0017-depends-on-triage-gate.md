# ADR-0017: The `Depends on: #N` rule in the triage gate

- Status: proposed (draft window per ADR-0011; opened 2026-12-01)
- Reversal cost: low - the rule is one sentence in `docs/protocol.md`
  plus the template field; removing both restores the current text.
- Authorization on record: owner directive on issue #10 (2026-12-01,
  human saucisson), which lists the triage-gate rule as an acceptance
  criterion and directs `make review PR=11` / `make merge-pr PR=11`.
- Renumbered from adr-0100 to adr-0017 on 2026-12-04: the decision
  amends the template constitution (`docs/protocol.md`), so it lives
  in the template series 0001-0099 (docs/rules.md) - owner directive
  of 2026-12-04 (chat).

## Context

The night worklist could not see dependencies between issues: sessions
claimed work whose prerequisite was not on `daily` yet (issue #10). The
task template gained a machine-readable `Depends on: #N` line, and
`scripts/night.py` skips candidates whose dependency is open or
unfetchable. The triage gate in `docs/protocol.md` must state the same
rule so a human reading the constitution sees it.

## Decision

The triage gate (day cycle, step 2) states that every `Depends on: #N`
line of an issue body must name a closed item for the issue to enter
the loop; otherwise the issue is labeled `blocked` with the reason.

Amendment (2026-12-09, issue #186): the protocol's section vocabulary
renamed with the unified loop - the triage gate is step 2 of the
working day (`docs/protocol.md`); the rule itself is unchanged. The
Context's `scripts/night.py` and night worklist references stay as
historical context.

## Consequences

- `docs/protocol.md` is a constitutional file; this draft records the
  human-directed edit per the N1 escape (draft ADR in the pull request).
- The rule is fail-closed: an unfetchable dependency parks the issue.
