# ADR-0007: The unattended loop - one headless session per item

- Status: accepted
- Date: 2026-11-07

## Context

The day loop assumes a human checks in at morning and end of day, but
nothing forces the human to watch the day itself. The wanted next
step: the developer agent works through several issues overnight with
nobody at the keyboard. Three properties must hold: approvals cannot
be answered interactively (the runtime profile is the only gate);
context must not accumulate across issues (an outer process cannot
type `/clear`); a failure at 3 a.m. must cost one issue, not the
night.

## Decision

- **One headless session per item, launched by a loop script**
  (`make night`): the process boundary IS the context reset, and an
  individual crash is isolated to its item. The loop owns the sequence;
  no session ever starts a second item.
- **Directive**: explicit (`make night ISSUES="12,13,14"` - the human's
  list, never edited by agents) or auto-discovered (`make night` with
  no ISSUES). In auto-discovery the loop derives the worklist from the
  repository - open issues and abandoned pull requests, triage gate
  applied, minus the `night-claimed` label - and each session picks
  ONE item and **claims it first**:
  `gh issue edit N --add-label night-claimed` (issues) or
  `gh pr edit N --add-label night-claimed` (recovery). No claim, no
  work. A failed attempt stays
  claimed; un-claiming is a human act, never an agent's.
- **Recovery** (auto-discovery only): an abandoned pull request is
  recoverable when it is open, targets `daily`, its head branch is
  `feat/N` or `fix/N` (an optional descriptive suffix after the number
  is tolerated - the number decides the backing issue), its backing
  issue carries `night-claimed`, and it is not claimed by another
  session. The resumption is named honestly on the pull request. A
  human can hand a pull request to the night by labeling its backing
  issue by hand.
- **Anti-spin**: the loop re-derives the worklist before every session
  and stops when no unclaimed item remains, when the session budget
  (`NIGHT_MAX_SESSIONS`) is spent, or when a session claims nothing.
- Pull requests are opened through `gh pr create` with a handwritten
  worklog card on the branch; a denied call is a stop-and-escalate
  signal; a session never rewrites `daily` (nothing does - the
  branches never diverge).
- **Two output channels**: stdout is the short, human-readable summary
  (one line per session, one verdict); the verbose trace lands in
  `.night/night-loop.log` (override: `NIGHT_LOG_FILE`). Session
  prompts are kept under `.night/sessions/<run>/`; a `still running`
  heartbeat logs every `NIGHT_HEARTBEAT_SECONDS` (default 60, `0`
  disables it).
- **Amendment 2026-12-09 - the unified loop** (owner directive of
  2026-12-09, chat, issues #179 and #183; PR #180 and the step-4
  rewrite): the loop of ADR-0015 merged into this one - there is one
  loop, `make loop`. The `ISSUES` directive and auto-discovery are
  gone: the directive channel is the control issue (label
  `loop-control`, titled with the running date, recycled and
  re-resolved per ADR-0023/0024), whose authorized comments reference
  `#N` (an issue or a pull request - the payload decides) and
  `#N after #M` (a dependency); comment order is the priority, one
  reference buys exactly one pass, consumed once per comment. An
  issue reference runs one developer session (the content-only
  contract, `.vibe/prompts/session.md`) then the review pipeline
  (ADR-0025) on the session's pull request; a pull request reference
  runs the pipeline directly. The claim (`night-claimed`, claimed by
  the loop), the triage gate, the recovery of referenced pull
  requests, the cost export, the escalation-evidence check and the
  label routing are unchanged. The settings rename `NIGHT_*` to
  `LOOP_*` (`LOOP_HEARTBEAT_SECONDS`, `LOOP_LOG_FILE`, `LOOP_MODEL`,
  `LOOP_SESSION_VERBOSE`, `LOOP_POLL_SECONDS`, `LOOP_ONCE`,
  `LOOP_WATERLINE`); the trace, the state and the prompts live under
  `.loop/`. The turn and time budgets die on the same directive
  (issue #183): a developer session runs to its natural end, and
  the only surviving bound is the reviewer session's reasoning-turn
  limit.
- **Amendment 2026-12-09 - the escalation watch** (issue #179): an
  item the loop parked with an escalation label (`blocked`,
  `needs-human`) is watched, its watermark recorded; a later
  authorized comment on the watched item is the answer, and the item
  is worked again at the next pass, ahead of new references. A closed
  item or a removed label drops the watch.
- The morning audit is unchanged: the day's `docs/worklog/` cards,
  the pull requests, the `needs-human` issues, and every
  claimed-but-unmerged item tell the night's story.

## Consequences

- Overnight autonomy with a bounded blast radius: one item per session,
  one session per context, the day's container unchanged.
- The morning audit reads the terminal; the post-mortem reads the log;
  a silent session is not a dead session.
- Negative: no cross-issue momentum inside one night (accepted - that
  is the point); `gh` must be installed and signed in (claims, pull
  requests, the CI watch); the machine stays on, the CLI stays signed
  in, CI must run unattended - operational requirements, stated
  plainly.
