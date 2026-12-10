# ADR-0024: The control issue is disposable loop state - re-resolved every pass, retired by stop

- Status: proposed (draft window per ADR-0011; opened 2026-12-08);
  amended 2026-12-09 for the unified loop (issue #183)
- Reversal cost: low - the change is one resolver rename with
  parking semantics, one refresh helper, one retire helper and
  the pass loop that calls them, their tests, this record and a
  few doc lines; removing them restores the startup-only
  resolution and the loop-ending stop of ADR-0015.
- Authorization on record: owner directive of 2026-12-08 (chat),
  which asked for exactly this behavior - the loop re-verifying
  at every turn whether the control issue still exists
  (recreating it if needed) so `make day` never needs
  relaunching day to day, and `stop` retiring the polled issue
  instead of ending the process.

## Context

ADR-0023 made the recycling a startup-only path: the loop
resolves the control issue once at launch, then polls that
number for the rest of the run. Two problems follow. A run that
crosses midnight keeps polling yesterday's issue - the dated
title that justifies the recycling is only checked once. And
`stop` ends the process (ADR-0015): the loop dies on the
machine, and relaunching it is a hands-on-keyboard act, which is
exactly what the attended loop exists to avoid - the human is
online but away from the keyboard.

The control issue is loop state, not configuration: nothing
about the run's identity depends on which issue number is
polled, and the consumed-reference state is keyed by comment id
and item number, so a fresh issue's ids can never collide with
a retired issue's.

## Options considered

1. Status quo (startup-only resolution, stop kills the
   process): rejected - both problems above stand.
2. Recreate only when the poll discovers the issue gone:
   rejected - a mid-run discovery would silently re-target the
   loop without the freshness check of ADR-0023; the resolver
   would exist twice, in two shapes.
3. A separate `kill` command for the process, `stop` retiring
   only the issue: rejected - two commands to document,
   authorize and audit for a distinction the human never asked
   for; the process already has a kill, the terminal it runs in.
4. Re-resolve on every pass, retire on stop: chosen - one
   resolver, called from one place, and the stop command becomes
   the same-day close-this-directive-file act the owner
   described.

## Decision

- Every poll pass resolves the open `day-control` issue before
  reading it (refresh_control_issue over resolve_open_control_issue):
  the number may rotate - a recycled or retired issue hands the
  loop its successor within one pass - and a failed resolution
  parks the pass instead of aborting the run: the persistent
  loop waits one interval and resolves again, the once mode
  ends its pass with the criteria-unmet exit code.
- `stop` alone on one line, in an authorized post-waterline
  comment, retires the polled control issue: the loop closes it
  (reason completed) with the fresh-issue contract as the
  closing comment - never the `#N` syntax, a reference is a
  human act - and keeps running; the next pass resolves a fresh
  issue, a bootstrap when the human has not pre-created one. An
  older `stop` never retires a fresh issue (the waterline rule
  of ADR-0015). A close that gh refuses leaves the stop on the
  issue: the next pass sees the command again and retries the
  retirement.
- The once mode keeps its exit contract: a stop retires the
  issue and ends the pass, the run reports criteria unmet, and
  the pool (ADR-0020) reads an unchanged exit code.
- There is no remote kill anymore: the process ends on the
  machine that runs it. A `stop` on one instance's control
  issue retires that issue and resets its queue: the instance
  opens a fresh issue on its next pass, nothing is excluded,
  and the other instances are untouched.
- **Amendment 2026-12-09 - the unified loop** (issue #183): the
  disposable control issue governs the unified loop's `loop-control`
  issue - `make loop`, settings `LOOP_ONCE` and `LOOP_WATERLINE`
  (ADR-0007 as amended). The re-resolve-every-pass rule and the
  stop-retirement semantics are exactly the ones this record
  defines.

## Consequences

- The loop outlives any single control issue: a day boundary, a
  human cleanup, a gh hiccup - each costs at most one parked
  pass.
- Negative: the human loses the remote kill; ending the process
  requires the machine. ACCEPTED on the owner directive of
  2026-12-08: the loop is meant to run unattended for days, and
  the terminal that launched it is the natural place to end it.
- Negative: a stop-and-recreate cycle can repeat within a day
  if the human retires a fresh issue by mistake - each stop is a
  human act, the waterline rule bounds it, and the fresh issue
  is empty, so the cost is one bootstrap.
- ADR-0023 is amended on the same directive: the recycling it
  records now runs on every pass instead of at startup. The
  template may edit its own records (docs/decisions/README.md);
  an instantiated repository would carry the amendment as a new
  ADR superseding its own 0023.

