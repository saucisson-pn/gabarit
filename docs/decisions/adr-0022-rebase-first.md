# ADR-0022: Rebase-first - the review refuses a stale base before any session

- Status: proposed (draft window per ADR-0011; opened 2026-12-08)
- Reversal cost: low - the guard is one flag-gated precondition in
  the review driver, its tests, and this record; removing the flag,
  the call site, and this record restores the previous behavior.
- Authorization on record: owner directive of 2026-12-08 (chat),
  which observed that the recovery contract never tells a resuming
  session to bring the head onto current daily, asked for the
  instruction in the session prompt (PR #144), and asked for the
  mechanical enforcement as a review-driver guard.

## Context

The merge lands only a fast-forward of the reviewed head
(ADR-0016), and the review record is SHA-bound: it covers exactly
the base-to-head walk it declares. A branch left on a base that has
since moved is therefore a sunk cost, not a style problem: the
review walks it whole, the merge driver refuses the
non-fast-forward head, and the rebase that follows rewrites every
SHA - the coverage record is void and the review runs again from
zero. The incremental walk (ADR-0021 draft) feels the same loss
through its checkpoint store, keyed to the walk base: a rebase
mid-cycle drops the store whole.

Today that failure surfaces at the merge, after the whole walk is
spent. The recovery contract of the session prompt never told a
resuming session to rebase first either - PR #144 adds the
instruction, and an instruction cannot enforce.

## Options considered

1. Documentation only (the session prompt, PR #144): adopted, and
   insufficient alone - a prompt instructs, a session can still skip
   it, and the sunk cost is paid in silence.
2. Keep enforcing at the merge (status quo): rejected - the
   detection works, the spent walk is the problem.
3. Refuse in the review driver, behind a flag: chosen - the failure
   moves to the cheapest moment, before any reviewer session spends
   a turn, and the admission stays controlled.
4. Refuse unconditionally: rejected - a gate-driver change lands
   default off through the N1 admission path, like
   `GABARIT_INFRA_RETRY` and `GABARIT_INCREMENTAL_REVIEW` before it.

## Decision

- Behind `GABARIT_REBASE_FIRST` (default off), the review driver
  checks one more precondition before any reviewer session runs: it
  fetches the base ref, resolves its tip and the head's merge-base
  with it, and refuses the review (exit 3, preconditions unmet -
  not a verdict, not an attempt) when the two differ. The refusal
  names both SHAs and the exact way out: rebase, push, wait for CI,
  re-run.
- A head that already contains the base tip passes: a
  daily-to-main sync pull request reviews unchanged.
- Flag off, the driver is byte-for-byte the previous behavior: the
  guard sits behind one flag read the walk never performs.
- PROPOSED, pending human acceptance: the recovery contract of
  `docs/protocol.md` names the rebase onto current daily as the
  first act of a resumed pull request - the session prompt (PR
  #144) already carries the instruction; the protocol edit follows
  the human's acceptance of this record.

## Amendment (owner directive of 2026-12-11, chat, issue #198)

The owner directed the rebase-first behavior to be unconditional and
active, superseding option 4 ("refuse unconditionally: rejected"):
the review driver now starts every walk with a fetch of the remote
base ref and a rebase of the branch under review onto its tip
(`rebase_onto_base` in `gabarit/review.py`), before any precondition
check. The rebase is a no-op when the branch is current; when it
rewrites commits the local HEAD moves and the existing
head-matches-pushed precondition refuses the review (exit 3), so the
rebased branch is pushed and CI re-run before any reviewer session
is paid. The `GABARIT_REBASE_FIRST` refusal guard stays for
consumers that still want the flag-gated check.

## Consequences

- A stale base stops costing a whole review walk: one fetch and two
  rev-parses refuse it before the first session starts.
- The guard is only as honest as its fetch: it fetches the base ref
  itself, so a stale remote-tracking ref cannot hide the staleness.
- Negative: a stacked pull request (a head based on another feature
  branch) is refused by design - the protocol knows one base, the
  pull request's own; and the sunk cost persists for every consumer
  that does not export the flag, until the human flips it and this
  record reaches acceptance (ADR-0011 G2).
