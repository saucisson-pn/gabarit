# ADR-0021: The incremental review walk - checkpoint by SHA, fail-fast on any finding

- Status: draft (draft window per ADR-0011; opened 2026-12-07;
  amended 2026-12-09 to drop the fix-cycle cap and the session time
  budget - owner directive, chat, issue #183)
- Reversal cost: low - the whole change is one flag
  (`GABARIT_INCREMENTAL_REVIEW`, default off) over the review walk;
  turning the flag off restores ADR-0006's walk exactly, and removing
  the machinery later is one revert of the implementing PR.
- Backing issue: #139 (carries `needs-human` until this draft is
  accepted, per the ADR-0011 driver step).

## Context

The review driver walks a pull request commit by commit (ADR-0006),
but the walk is all-or-nothing in both failure directions:

- A protocol failure at any commit destroys the run whole - observed
  2026-12-07 on saucisson-pn/layered-data PR #95: the first per-commit
  session answered outside the JSON contract, exit 2, no report
  posted, fourteen sessions of walk never started and attempt 2 of 3
  re-pays everything.
- After an exit-1 verdict the mandatory re-run re-reviews every commit
  from scratch: nothing is cached, so the reviewed prefix is paid
  once per fix round - and on a stacked queue (layered-data, lisage:
  walks of 60 to 100 commits sharing their bases) the same commits
  are re-reviewed in every pull request that carries them.

The review session is by far the dominant cost of the loop; CI on the
same repository concludes in about a minute. An all-or-nothing walk
spends that dominant cost in the worst possible order: it reviews
commits whose fate a first finding already decided.

## Options considered

1. Status quo: the whole walk per attempt, findings batched at the
   end. Rejected: it re-pays the prefix per fix round and burns full
   walks on doomed attempts; the PR #95 failure shape loses
   everything to one bad session.
2. Post each commit's review on the pull request as it completes,
   in addition to the aggregated report. Rejected alone: a partial
   post is not a verdict, and comment volume on a 100-commit walk is
   noise; the persistence it wants is cheaper as a local checkpoint
   keyed by SHA.
3. Checkpoint the walk by SHA and fail-fast on the first commit with
   any finding, behind a flag (chosen): the prefix is never re-paid,
   a protocol failure loses only the un-checkpointed suffix, a faulty
   commit is fixed before its descendants are reviewed, and the
   aggregated report of the completed walk stays the only gate
   record.

## Decision

- Behind `GABARIT_INCREMENTAL_REVIEW` (default off,
  engineering-rules N1), the walk checkpoints every clean commit by
  full SHA under `.review/checkpoints/pr-<N>.json` after its session;
  a resumed run re-uses the checkpointed prefix - exact SHA match
  over the same walk base - and pays only the unreviewed suffix.
- The walk stops at the first commit carrying ANY finding (one
  level since ADR-0026: a finding is an error): a progress comment posts that commit's
  findings at once and the run exits 1. The stop is not a verdict:
  the comment deliberately carries none of the lines the merge driver
  and the main sync gate parse back (`## Reviewer agent report`,
  `reviewed head:`, `Reviewed walk:`), so a partial walk can never
  read as a gate record (issues #41, #50).
- The fix cycle is the developer's ordinary rework, one commit at a
  time: amend the faulty commit itself, rebase the descendants on
  it, push, wait for CI, re-run `make review` - the prefix is never
  re-paid, and each commit lands review-clean at its own SHA.
- A commit slot - identified by its parent SHA, which an amend keeps
  - is capped at three fix cycles by default: the cap is read per run
  from `GABARIT_FIX_CYCLE_CAP` (owner directive of 2026-12-08, issue
  #154), the recorded stops persist in the checkpoint store, and the
  cap is re-evaluated on every run - change the variable between
  runs and the counts carry over. An invalid value fails closed
  (exit 2, the shared reader contract), and a value below 1 parks
  every finding-bearing slot at once: the owner's explicit choice,
  never a silent clamp. A stop past the cap at the same slot
  triggers a different rewrite strategy, not an escalation
  (ADR-0026): corrections that do not hold mean the rewrite
  strategy is wrong, so the rework agent rewrites the commit
  differently instead of amending again - no arbiter, no human, the
  loop continues until a pass emits zero findings. This replaces,
  in the incremental mode, the
  three-attempts-per-issue budget: the slot is where the spin
  actually lives, and a walk that advances its prefix is progress,
  not a failed attempt.
- Amendment (owner directive of 2026-12-09, chat, issue #183): the
  fix-cycle cap is removed - `GABARIT_FIX_CYCLE_CAP` dies with it.
  A faulted slot is reworked until it passes; the recorded stops
  stay in the store for the record, and nothing parks on a count.
  A contested finding is argued in the open on the pull request; a
  fix beyond the session is the session's honest blocked ending.
- Behind `GABARIT_ASSEMBLY_REVIEW` (default off,
  engineering-rules N1, issue #171), the incremental walk
  becomes the fallback of the assembly loop: the rework agent
  carves the pull request into self-contained commits and
  reviews each at birth (`gabarit review-commit`, PR #170),
  and the walk consumes the registry's birth verdicts by full
  SHA - a commit whose birth verdict is clean is never re-paid,
  a commit whose verdict carries findings stops the walk with
  those findings, and a rewritten commit (its SHA changed)
  loses its verdict and is reviewed fresh. The walk, not the
  verdicts, stays the only gate record: birth verdicts carry
  none of the gate's lines, and the aggregated report of a
  completed walk still gates the merge.
- Amendment (owner directive of 2026-12-15, chat): the walk's
  reviewer sessions batch. Behind `GABARIT_REVIEW_BATCH` (default
  off, engineering-rules N1), consecutive commits that each need a
  session share ONE reviewer session while their summed probe count
  (additions plus deletions, tests excluded) stays within
  `GABARIT_REVIEW_BATCH_MAX_LINES` (default 350, fail-closed on any
  invalid value): the measured session cost is fixed per session,
  not per line - one to three minutes across an 11-to-401-line range
  on the layered-data rebuild queue - so the cap buys the flat zone
  whole. The batch's answer contract adds the commit's full SHA to
  every finding, the checklist closure runs per member against that
  member's own diff (ADR-0026), and an answer naming a commit
  outside the batch is a protocol violation, never a guess. The stop
  is the batch's: the first member carrying findings stops the
  walk, the members before it are checkpointed clean, and every
  faulty member of the batch is on the stop comment's record - the
  registry is the memory, no finding a session saw is dropped. The
  fail-fast order is amended at the batch grain: within a batch,
  descendants are reviewed before their ancestors are known clean -
  the price is a fraction of one session, accepted on the same
  measurement, because the members after a faulty one are
  invalidated by its amend anyway, batch or not. A single commit
  over the cap still forms its own batch: admission stays the size
  door's job (R8), never this cap's.
- The goal-evidence check stops the walk before any session runs:
  driver-verified findings cost no session.
- The composition pass (engineering rule H5), the aggregated
  comment, the report binding and the merge gate are unchanged: in
  the incremental mode a completed walk's per-commit findings are
  empty by construction, and the composition pass remains the
  closing judgment.

## Protocol consequences (first item accepted 2026-12-08, the rest
proposed)

- The fix cycle rewrites the feature branch (amend plus rebase),
  which today's protocol forbids outright ("no force-push
  anywhere"). Proposal: narrow the rule to the protected branches -
  `main` and `daily` are never rewritten, never force-pushed, as
  ever - while a feature branch before its merge is rewritable under
  this contract. The reviewed prefix is keyed by SHA, so rewriting
  the unreviewed suffix invalidates nothing that a review
  established. The `docs/protocol.md` edit itself is a human act:
  this draft is the record, the acceptance is the ADR-0011 step.
  Accepted by the human on 2026-12-08 (the repository owner, on
  the record): the constitutional edit landed in the pull request
  backed by this issue - `AGENTS.md`, `docs/protocol.md`,
  `docs/rules.md` and the session prompts now carry the narrowed
  rule, and the fix lands in the faulted commit itself, never in
  an additive commit.
- The session time budget (`NIGHT_TIME_LIMIT_SECONDS`) becomes a
  safety net rather than a work quota: a killed session loses only
  the un-checkpointed suffix, and the loop resumes from the
  checkpoint on the next reference. Sizing the budget to the item
  (a base plus a per-commit increment) is a separate, smaller
  change this draft does not decide. Superseded by the owner
  directive of 2026-12-09 (chat, issue #183): the session time
  budget is removed outright - the checkpointing keeps a killed
  session cheap, no quota is needed.

## Consequences

- The dominant cost is spent in the right order: no commit is
  reviewed before its ancestors are clean, and no clean commit is
  reviewed twice.
- A protocol failure mid-walk costs one session, not a walk; the
  PR #95 shape would have lost a single session to the same
  provider fault.
- Negative: a finding the head would have dissolved now costs a fix
  cycle - the composition pass's supersession (issue #50) mostly
  idles in the incremental mode. Accepted: the protocol already
  demands each commit green and self-contained (probe-merge, one
  idea per commit), so a per-commit finding is a defect of that
  commit, not a state the head outgrows.
- Negative, batched mode only: within a batch the fail-fast order
  is spent - descendants are reviewed before their ancestors are
  known clean, and a finding parks the whole batch. Accepted by the
  owner on the measured flat session cost: the loss is a fraction of
  one session, and a faulted commit's amend invalidates the
  descendants' verdicts regardless of batching.
- Negative: one more flag on the loop; with it off (the default)
  nothing changes and ADR-0006's walk stands.
