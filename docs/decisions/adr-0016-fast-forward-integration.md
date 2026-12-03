# ADR-0016: Fast-forward integration and the coverage-proven main sync

- Status: proposed (draft window per ADR-0011; opened 2026-12-03)
- Reversal cost: medium - the drivers, the gates and this record revert
  with one revert commit each; the GitHub settings revert in the
  repository UI.
- Authorization on record: owner directive of 2026-12-03 (chat), which
  approved fast-forward-only integration into `daily`, a mechanical
  "light review" for the daily-to-main sync with the merge reserved to
  the owner's GitHub button click or an explicit order, and directed
  that the agent verify the branch protections match those constraints.
  A later owner directive of 2026-12-03 (chat) fixed the protections
  as option A: no linear-history requirement on either branch; the
  merge commit stays the only merge method everywhere; rebase and
  squash stay disabled; force pushes stay forbidden; the quality and
  security gates stay required.

## Context

ADR-0005 landed pull requests into `daily` through the GitHub merge
API with rebase preferred. A rebase merge rewrites every SHA: the
review record posted on the pull request names head `H`, and the
commits that reach `daily` are new objects no report covers - the
record and the history disagree by construction. The same disagreement
made the daily-to-main review the only honest sync gate, and that
review is the expensive one: one session per commit over the whole
`main..daily` range, re-judging commits that were already reviewed one
by one when they landed.

The fast-forward push removes the disagreement at the source: the
reviewed SHAs are the landed SHAs. Once that holds, a posted review
report covers an exact, mechanically checkable range - the base-to-head
walk it declares - and the main sync can gate on the records instead
of re-running the sessions.

## Decision

- Pull requests land on `daily` by ONE fast-forward push of the
  reviewed head (merge driver, `make merge-pr`). The merge API path is
  gone; a head that is not a fast-forward of `daily` is refused - the
  branch rebases, re-pushes, and re-reviews, the driver never rewrites
  anything.
- The posted review report declares the reviewed walk
  (`reviewed walk: \`base...head\``) beside the reviewed head; the
  record on the pull request is the coverage record.
- The main sync (`make sync-main PR=N`) proves the `main..daily` range
  mechanically: every commit covered by a posted review walk of a
  merged pull request, or a direct commit carrying its worklog card
  (the issue #22 rule). Anything uncovered fails closed, every SHA
  listed; the full reviewer session over the range stays the fallback
  for an uncovered range.
- A covered range produces a coverage record posted on the
  daily-to-main pull request. The human merges - by the GitHub merge
  button, or by an explicit order to the agent; the order alone
  (`MERGE=1`) makes the driver push, and the push is a fast-forward
  of `daily` onto `main`: same SHAs, nothing rewritten.
- The repository settings match the protocol, and
  `make verify-protection` checks them, fail closed: merge commits are
  the only allowed merge method, on both branches (the human's
  button); rebase and squash are disabled repository-wide (no button
  anywhere can rewrite a SHA); `daily` and `main` are protected, force
  pushes are forbidden on both, the quality and security gates are
  required on both, and neither branch requires linear history
  (owner directive of 2026-12-03, protections option A): the agent
  path into `daily` is the fast-forward push - linear by construction
  - and the requirement would refuse the human's merge button, the
  one allowed method, which preserves every SHA.

## Consequences

- The merge record and the history agree by construction: a posted
  report covers exactly the commits that landed, at the exact SHAs
  the review judged.
- The expensive daily-to-main review becomes the exception, not the
  rule: a covered range needs no session, and the sync cost stops
  growing with the day's commit count.
- Transition, honestly: the commits already on `daily` landed by
  rebase merge - no walk covers them, and the first sync after this
  record fails closed. The current backlog unblocks through the
  fallback (one full reviewer session over the range) or never;
  coverage starts with the first fast-forward merge.
- The protection gate verifies the classic branch-protection API
  surface; rulesets are out of its scope - named, not guessed. The
  gate never changes a setting: fixing a protection is a human action
  by definition.
- Negative: a `--merge` flag now exists that pushes to `main`; it is
  worthless without the coverage gate passing first, and the protocol
  reserves it for an explicit human order - a session that pushes it
  on its own initiative violates the constitution visibly, in the
  history and in the record.
