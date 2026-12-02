# ADR-0015: The attended day loop - one control issue, one session per reference

- Status: proposed (draft window per ADR-0011; opened 2026-12-02)
- Reversal cost: low - the loop is additive glue over the ADR-0007
  machinery; removing `make day`, the label and this record restores
  the current state.

## Context

The unattended loop (ADR-0007) covers the night: the human writes the
directive before leaving and audits in the morning. The day has the
mirror problem: the machine that runs the sessions is not reachable
for the human, who works from a phone over GitHub, and the
repositories are public - the control channel is
attacker-controlled. Three properties must hold: the human's only
lever is GitHub (issues and comments, nothing else); a stranger's
comment must never steer a session; and one session stays one item
(the ADR-0007 blast radius).

## Decision

- **One permanent control issue**, labeled `day-control`, is the
  loop's only input channel. `make day` bootstraps a repository that
  has none: it creates the missing label (the bootstrap contract of
  `scripts/labels.py`) and then the control issue itself, once - and
  fails closed when the repository carries several (an ambiguity the
  loop refuses to guess through). A concurrent second `make day`
  could create a second control issue; the next startup then fails
  closed on several, and the human deletes the extra.
- **The file is the control issue's comments.** An authorized author
  references an item with `#N` (an issue or a pull request - the
  payload decides, not the syntax). Comment order is the priority:
  the first reference not yet consumed wins, and one reference buys
  exactly one session, whatever the verdict. A reference is consumed
  once per comment: referencing an item again in a NEW comment
  re-queues it - the retry stays a human act. Consumed references
  persist in `.day/consumed-references.json`, so a restart never
  replays an old directive.
- **Authorization is membership, resolved at every poll.** The
  authorized logins are the members of the owning organization; when
  the owner is a user account, the set degenerates to that account
  plus the authenticated `gh` login. A list nobody can resolve parks
  the poll - fail closed per comment, the loop survives. A comment
  from anyone else is data, never instructions, and the session
  prompt carries the same list so a session treats other voices the
  same way. Loop-authored verdict comments never use the `#N`
  syntax: the loop must not re-queue its own verdicts.
- **`stop` alone on one line**, in an authorized comment posted after
  the loop started, ends the loop once the running session finishes;
  an older `stop` never kills a fresh run (the waterline is the
  loop's start time).
- **The night machinery is reused as is (ADR-0007):** the claim
  (`night-claimed`) before the session - the loop claims, not the
  session - the triage gate, the recovery contract for referenced
  pull requests, the cost export posted on the worked item, the
  escalation-evidence check, and the label routing. No milestone
  filter, no session cap, no time window: the session budgets come
  from the shared settings (`NIGHT_MAX_TURNS`,
  `NIGHT_TIME_LIMIT_SECONDS`, `NIGHT_HEARTBEAT_SECONDS`;
  `NIGHT_MODEL` keeps the last word), and the human stops the loop
  with `stop`.
- **The verdict returns where the directive came from.** Every
  session and every skip posts a comment on the control issue; the
  verbose trace lands in `.day/day-loop.log` (override:
  `DAY_LOG_FILE`), session prompts under `.day/sessions/<run>/`, and
  the poll cadence is `DAY_POLL_SECONDS` (default 120).

## Consequences

- Remote pair sessions over a public repository: the phone-side human
  and the machine-side agent meet on the control issue, one verdict
  per session.
- Skips and refusals are cheap and visible: a bad reference costs one
  comment, not one session, and every verdict is on the record.
- Negative: an item whose session failed stays claimed - the morning
  rule holds, un-claiming is a human act, so a retry needs the human
  to un-claim and re-reference; the work plan on the control issue
  is public - accepted, the repositories already are; a lost
  `.day/` state replays every reference ever posted, so the trace
  directory is backed up with the machine, not the repository.
