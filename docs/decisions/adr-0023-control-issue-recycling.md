# ADR-0023: Control-issue recycling - the day loop closes a stale-dated control issue and creates the day's dated one

- Status: proposed (draft window per ADR-0011; opened 2026-12-08;
  amended the same day by the second owner directive - the
  per-pass resolution and the stop retirement are recorded in
  ADR-0024);
  amended 2026-12-09 for the unified loop (issue #183)
- Reversal cost: low - the recycling is one resolution path of the
  control-issue resolver (the keep-or-recycle helper and its
  close and bootstrap partners), its tests, this record, and a
  few doc lines; removing the path, the tests, this record, and
  the doc lines restores the permanent-issue behavior.
- Authorization on record: owner directive of 2026-12-08 (chat),
  which asked for exactly this behavior - the previous control
  issue closed at `make day` launch, a clean issue titled with the
  current date recreated.

## Context

The control issue of ADR-0015 is permanent: the loop bootstraps it
once, then polls it for the rest of the repository's life. Its
comment stream is the directive file - re-queues, verdicts, skips -
so it only thickens: every poll re-reads the whole history, the
human wades through stale verdicts to reach the live directives,
and the consumed-reference state accumulates pairs no future
comment can ever replay. The directive file of a running day is a
few comments tall; the permanent issue carries every day before it
for free.

GitHub offers no issue deletion, so the audit trail of the verdicts
must survive somewhere regardless: closing keeps the history
readable while the directive file restarts empty.

## Options considered

1. Status quo (one permanent issue): rejected - the directive file
   grows without bound and the poll pays for the whole history
   every cycle.
2. Delete the old control issue: rejected - the API offers no
   issue deletion, and the comment history is the loop's audit
   trail.
3. Recycle at every launch: rejected - a same-day
   crash-and-relaunch would orphan references posted between the
   launches for no benefit; the issue of the running day is already
   clean.
4. Recycle when the open control issue does not carry the launch
   day's date: chosen - the dated title is the freshness marker; a
   same-day restart keeps its issue, its comments and its consumed
   state coherent, and a new day starts from an empty directive
   file.

## Decision

- The control-issue title carries the running date (`Day loop
  control issue (YYYY-MM-DD)`, UTC like every timestamp of the
  loop). On every pass (ADR-0024) the resolver keeps the open control issue
  whose title matches the running date, and closes any other
  (reason completed) with a comment that names the day's successor
  issue and states that references do not carry over; it then
  bootstraps the day's issue exactly as a repository with none.
- The closing comment never uses the `#N` syntax: a reference is a
  human act, and the loop does not re-queue what a human posted on
  the superseded issue - unconsumed references are re-queued by
  the human on the day's issue.
- A close that gh refuses leaves the stale issue in charge of the
  run, warned: the loop never leaves zero or several open control
  issues by half measures. A refused successor after a successful
  close parks the pass (ADR-0024): the next resolution retries,
  and the closing comment already told the human where directives
  go.
- Zero open control issues bootstraps exactly as before; several
  park the pass, fail closed (ADR-0015, ADR-0024).
- **Amendment 2026-12-09 - the unified loop** (issue #183): the
  recycling governs the unified loop's control issue - label
  `loop-control`, title `Unattended loop control issue (YYYY-MM-DD)`,
  launched by `make loop` (ADR-0007 as amended). The per-pass
  resolution, the dated freshness marker, the no-carry-over closing
  comment and the fail-closed ambiguity handling are exactly the ones
  this record defines. The parenthetical ADR-0015 citation above
  reads, after the supersession, as ADR-0007.

## Consequences

- The directive file starts empty every day: the poll never
  re-reads a previous day's history, and the consumed-reference
  state stays coherent - the comment ids of a closed issue can
  never collide with the day's issue.
- The once-mode pool passes (ADR-0020) recycle through the same
  per-pass resolution path: a pass that starts after midnight
  opens the new day's issue, and the closing comments of the
  pool's instances record the rotation.
- Negative: an unconsumed reference posted on the superseded issue
  is not carried over - the closing comment states it, and the
  human re-queues it; a human who misses the comment loses the
  re-queue. ACCEPTED 2026-12-08 by the human's directive, which
  asked for the clean-issue behavior knowing the references do
  not carry over; the protocol consequence below follows the same
  authorization.
- The protocol consequence is accepted on the same owner directive
  of 2026-12-08: `docs/protocol.md`, `AGENTS.md` and the driver
  docstring name the recycling; the edits land with this record.
