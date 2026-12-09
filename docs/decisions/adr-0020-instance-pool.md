# ADR-0020: The instance pool - one day agent across the sibling instances

- Status: draft (draft window per ADR-0011; opened 2026-12-05);
  amended 2026-12-09 for the unified loop (issue #183)
- Reversal cost: low - the pool is pure composition over the day loop
  (it runs `make day` per instance, never calls `gh` itself); disabling
  the flag restores the exact current behavior, and removing the module
  later is one revert of the implementing PR.
- Backing issue: #125 (pull request #126).

## Context

Several gabarit instances live as sibling checkouts under one parent
directory (this repository plus its product instances). Running one
attended day agent per instance means one human watching N control
issues; a single agent rotating over the instances is simpler to
operate. The pool composes the ADR-0015 day loop: `make day-pool` from
any instance visits every sibling in turn and runs `make day` there
with `DAY_ONCE=1` and a shared `DAY_WATERLINE`, so at most one session
runs at any time and a `stop` comment stays fresh pass after pass.

## Options considered

1. One pool agent rotating over the instances (chosen, flag-gated,
   default off). The pool is composition only: it never reads a control
   issue, never posts a verdict, never calls `gh`; the directive
   protocol stays exactly ADR-0015's.
2. One shared control issue for the whole pool. Rejected: it changes
   the control channel itself (a constitutional change to ADR-0015),
   and a stranger's comment on a public issue steering any instance is
   exactly what ADR-0015's authorization rule exists to prevent.
3. No pool: run each instance's day loop separately. Status quo;
   rejected as the default because the operational cost is N watched
   control issues for one human.

## Decision

- `gabarit day-pool` / `gabarit night-pool` (Makefile targets
  `day-pool` / `night-pool`) rotate over the sibling instances:
  discovery (subdirectories whose Makefile exposes `day:` and
  `night:`, alphabetical) or an explicit `POOL_ROTATION` list,
  fail-closed on a non-instance name.
- The pool pins `DAY_ONCE=1` and a shared `DAY_WATERLINE` per pass;
  `night-pool` runs auto-discovery only (`ISSUES`/`MILESTONES` empty).
- The pool ships behind `GABARIT_POOL`, default OFF
  (engineering-rules N1); this ADR merges in draft status, and the
  backing issue keeps its tracking label until the human accepts the
  draft after the ADR-0011 window.
- The protocol documentation of the pool lives in `docs/protocol.md`
  (the constitutional file this draft accompanies).
- **Amendment 2026-12-09 - the unified loop** (issue #183): the pool
  composes the loop of ADR-0007 as amended - `make loop-pool`
  replaces `day-pool` and `night-pool`, discovery looks for the
  `loop:` target, and a pass runs `make loop` with `LOOP_ONCE=1` and
  a shared `LOOP_WATERLINE`. The night pool's auto-discovery pass is
  gone with the night loop's auto-discovery. The composition-only
  rule is unchanged: the pool never reads a control issue, never
  posts a verdict, never calls `gh`.

## Consequences

- One human operates the whole family of instances from one machine,
  one session at a time - the sequential rotation is the single-agent
  guarantee, no lock needed.
- Negative: the pool is one more long-running loop to supervise; with
  the flag off (the default) nothing changes.
- Negative: a pool pass works at most one reference per instance, so a
  busy instance waits its turn - accepted, comment order is the
  priority inside each instance.
