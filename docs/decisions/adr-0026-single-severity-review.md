# ADR-0026: Single-severity review - findings are errors, no human in the loop

- Status: draft (draft window per ADR-0011; opened 2026-12-09)
- Reversal cost: medium - the severity ladder is a convention across
  the checklist, the driver's finding format, the reports and the
  merge criterion; restoring it means reverting this record, the
  checklist edit and the driver pull requests that implement it.
- Authorization on record: owner directives of 2026-12-08 and
  2026-12-09 (chat): no escalation to the human anywhere in the
  review cycle; a single finding level covering every demand, the
  compiler discipline ("every warning is an error"); no arbiter -
  the loop continues to perfection; no per-PR budgets; the reviewer
  sees its previous reviews, through the public record of the pull
  request.

## Context

The three-level ladder (BLOCKING, TO-FIX, SUGGESTION) was observed
churning on saucisson-pn/layered-data PR #96 (2026-12-09): the same
magic-literal fact was flagged SUGGESTION, then BLOCKING, then
TO-FIX, then SUGGESTION again across four rounds - severity was the
reviewer's only discretionary axis, and a regenerated session has
no memory of its own calibration. The ladder also inverted between
the review modes: a single SUGGESTION parked the incremental walk
(no completed walk, no report, no merge) while the merge gate itself
refuses only BLOCKING findings. And the ladder's routing has no
reader left: in the day/night split the machine reads every finding
anyway; nobody triages severity.

## Options considered

1. Keep the ladder, discipline the reviewer into a stable severity:
   rejected - it asks a regenerated session to imitate a judgment it
   cannot see, and PR #96 shows the instruction does not hold.
2. Keep the ladder, add an arbiter session for contested findings:
   rejected by the owner - the loop continues to perfection: no
   arbiter, no human.
3. One finding level with the checklist as the closed rule set, and
   the pull request's public record as the reviewer's memory:
   chosen - the discretionary axis disappears instead of being
   disciplined.

## Decision

- One finding level: a finding is an error. The severity columns
  leave the checklist, the driver's finding format, the reports and
  the merge criterion; the merge gate becomes zero findings on
  every commit of the head.
- The checklist is the closed universe of findings: a finding must
  cite a rule of the checklist and must live on the diff of the
  commit it flags. The driver refuses a finding without a rule
  citation or outside the diff - not counted, named in a warning.
  A rule not worth an error is not a rule: it leaves the checklist
  (a pruning pass accompanies this record).
- A real problem with no rule to cite is not a finding: the
  reviewer raises it as an issue through the driver; it never gates
  the merge, and the next day owns it.
- No arbiter and no human escalation: the loop runs until a pass
  emits zero findings. The only terminations are convergence and
  infrastructure death. The `needs-human` label leaves the review
  cycle; the human keeps the end-of-day read, which is a cadence,
  not an escalation.
- No per-PR budgets: no turn or wall-clock caps on the rework loop.
  A session dies of infrastructure, the record states it, and the
  next pass resumes from the record.
- The reviewer's memory is the pull request's public record: the
  driver extracts the slot's previous findings and the fix delta -
  only the slot's facts - into the frozen bundle. A fact already
  judged is settled unless the fix touches it.
- The bundle is frozen and compiled by the driver: the reviewer
  session never converses with the author of the code it judges.
- The per-slot fix-cycle counter (ADR-0021, `GABARIT_FIX_CYCLE_CAP`)
  stops being an escalation threshold: at the cap, the next act is
  a different rewrite strategy, never a human.

## Consequences

- The severity churn of PR #96 becomes structurally impossible: one
  level, and the memory settles re-found facts.
- The two review modes align: any finding parks the walk, any
  finding blocks the merge, identically.
- Every finding must actually be fixed: the correction cost rises
  by exactly the findings the ladder used to grade down. The
  checklist pruning keeps that cost honest - the rule set shrinks
  to what is worth an error.
- Negative: a false positive is satisfied, not argued - complying
  with a wrong finding is usually cheap (a named constant), and the
  checklist closure keeps findings local. When a wrong finding is
  expensive to satisfy, the loop has no exit by design; the
  end-of-day read sees it.
- Negative: nothing mechanical bounds a divergent loop any more -
  no budget, no arbiter, no cap that parks. The memory registry is
  the only convergence mechanism, and it is load-bearing.
