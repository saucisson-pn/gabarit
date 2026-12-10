# ADR-0025: Commit consolidation - a coherent, incremental history before the per-commit review

- Status: proposed (draft window per ADR-0011; opened 2026-12-08)
- Reversal cost: low - the pass is one driver command, one session
  prompt, and this record; deleting the three restores the previous
  flow.
- Authorization on record: owner directive of 2026-12-08 (chat), which
  asked for a first pass at merge-validation time - analyze every
  commit of the pull request and rewrite them into coherent,
  incremental sets before the per-commit review runs - answered on
  the record (a non-incremental residue warns while the review
  proceeds, never a gate), and owner directives of 2026-12-09 (chat),
  which moved the pass to a dedicated rework session, made the
  pipeline driver its spender, and removed the rework-cycle cap
  (issue #183).

## Context

The feature branch is the developer agent's working record, and the
record accumulates: fix cycles amend the faulted commit and rebase
the descendants (ADR-0021), a resumed session rebases the head onto
current `daily` (PR #144, ADR-0022), and a pull request opened by
another hand - Dependabot, another agent, a human - never followed
the one-idea-each discipline in the first place. The per-commit
review validates every commit in isolation; it never judges the
SHAPE of the sequence. A branch can review clean and still merge a
diary: fragments of one idea split across commits, fixup residue,
sets that only make sense read together. What lands in `daily` is
the sequence, and the merge is the last moment the sequence can be
shaped.

## Options considered

1. Nothing (status quo): rejected - nothing shapes the sequence
   today, and the merge is the last chance.
2. A mechanical guard in the review driver: rejected - the grouping
   is semantic judgment (which commits form one coherent,
   incremental set); a heuristic would gate on the wrong axis, and
   a reviewer session would spend the walk's own budget on it.
3. An instruction the integrating agent executes at
   merge-validation time: chosen - the agent already holds every
   fact (the walk, the messages, the diffs) and already owns the
   branch rewrite (the ADR-0021 fix cycle, the narrowed force-push
   ban of issue #147).
4. Gate the review on the consolidation: rejected by the owner - a
   residue that cannot be made incremental warns in a comment and
   the review proceeds.

## Decision

- The consolidation pass is the first act of the review-and-merge
  step: before the walk runs on a pull request being integrated into
  `daily`, the integrating side analyzes every commit of the pull
  request, groups them into coherent sets - one idea per set,
  Conventional Commits - and rewrites the branch so the sets form an
  incremental sequence: each set builds on the previous one and
  leaves the branch in a coherent state.
- The rewrite is ordinary git (rebase, fixup) and one
  `--force-with-lease` push of the pull request's own branch: the
  force-push ban covers the protected branches only (issue #147),
  `daily` and `main` stay unwritable as ever (ADR-0016), and the
  worklog card commit stays its own commit.
- The grouping is the rework session's judgment, stated on the
  record: when the rewrite changed the head, a comment on the pull
  request names each set - its commits by short SHA, its one idea -
  and the comment deliberately carries none of the lines the merge
  driver and the sync gate parse back (issues #41, #50).
- A residue that cannot be made incremental - a genuine ordering
  inversion - is named as a warning in the same comment, and the
  review proceeds on the head as it is: the pass warns, it never
  gates.
- Amendment (owner directive of 2026-12-09, chat): the pass moved
  from merge-validation time to a dedicated rework session, the
  first act on a pull request admitted to the loop - before any
  review. The session soft-resets the branch to its merge-base with
  `daily` (the squash) and re-carves the working state into the sets:
  one idea each, Conventional Commits, light (a few hundred lines at
  most), self-contained with their tests - tests that pin behaviors
  rather than inflate counts. Each assembled commit is reviewed at
  birth (`gabarit review-commit`, ADR-0021 draft): a verdict with
  findings is fixed in the commit itself before the next is
  assembled, under the same fix-cycle cap and strategy-change rule.
  The session ends at the push; the walk and the merge stay the
  pipeline's acts (the assembly mode consumes the birth verdicts,
  ADR-0021 draft).
- Second amendment (owner directive of 2026-12-09, chat): the rework
  session is the loop's single history-surgery actor, not a special
  path for one kind of author. Every pull request the pipeline
  admits gets the same contract, whatever its branch name in this
  repository - a fork's branch never does. An already coherent
  history the walk faulted in one commit is fixed in place (amend
  that commit, rebase the remainder, the ADR-0021 fix contract); a
  diary re-carves from the merge-base. The session resumes from its
  own `## Rework session state` comment - never from scratch - and
  writes the missing worklog card itself. Its contract lives at
  `.vibe/prompts/rework-session.md`, and the driver
  `gabarit pipeline` (`make pipeline PR=N`) spends it: review, rework
  on findings, merge on a clean verdict, under a rework-cycle cap
  (`GABARIT_REWORK_CYCLES`, default 3) that parks the pull request
  instead of looping.
- Third amendment (owner directive of 2026-12-09, chat, issue
  #183): the rework-cycle cap named above is removed -
  `GABARIT_REWORK_CYCLES` dies with it. The pipeline reworks a pull
  request until the walk is clean or a protocol failure parks it;
  convergence is the contract (ADR-0026), never a count.
- The consolidation runs before the FIRST review: the coverage record
  is SHA-bound (ADR-0016) and a rewritten SHA is unreviewed history,
  so the review of the consolidated head re-pays the rewritten
  commits. Rewriting between review rounds is the fix cycle's
  business (ADR-0021), not this pass's.

## Consequences

- `daily` receives the coherent, incremental sequence, not the
  working diary: the history a bisect walks tomorrow.
- The pass costs one re-carve (or one amend), one CI wait on the new
  head, and the review re-paid on the rewritten commits; the
  incremental store tolerates the rewrite by design (parent-SHA
  keys: the surviving slots keep their counts, the vanished ones die
  with their SHAs).
- The pipeline's verdict comment is loop-authorship, not review
  authorship: it carries none of the merge gate's lines, so nothing
  parses it back as evidence.
- Negative: a pull request whose branch another session still works
  on cannot be re-carved from under it - the pipeline runs one pull
  request at a time, and a shared branch waits.
