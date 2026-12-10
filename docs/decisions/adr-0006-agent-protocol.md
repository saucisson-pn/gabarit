# ADR-0006: Agent protocol - two roles, isolated local review

- Status: accepted
- Date: 2026-11-06
- Amended 2026-12-09 (owner directives, chat, issues #181 and #183):
  the contact channel is GitHub-only and the work budgets are
  removed.

## Context

One agent developing and reviewing itself degenerates into correlated
judgment: the reviewer inherits the author's blind spots and
rationalizes them. A pay-per-token API reviewer re-sends the whole
rule corpus per review; the project's coding agent (Vibe Code) runs
locally on the plan's included usage - the same review as a headless
local session costs no API tokens. Agents must also reach the owner
with a notification that actually pushes, with a severity contract.
In practice, approval prompts froze the working day: the CLI asked
before every shell command. And a session that ends "the review will
happen once CI finishes" is attended thinking - a headless session
never resumes.

## Decision

- **Two roles**: the developer agent implements; the reviewer agent
  reviews with **isolated context** (spec + diff + rules only, never
  the author's reasoning), a **counterexample-seeking method**, and a
  structured report (BLOCKING / TO-FIX / SUGGESTION with `file:line`
  evidence). A different model family is preferred for consequential
  changes.
- The reviewer runs as **one headless local Vibe Code session per
  commit** of the pull request, each in a fresh empty directory whose
  only content is that commit's bundle: the pull request goal, the
  commit's own message (the claim the diff is judged against), and
  that commit's diff. The review driver recomputes every count
  locally, aggregates the per-commit reports, fails closed, and
  exits 0 (clean) / 1 (blocking) / 2 (protocol failure, never
  mergeable) / 3 (preconditions unmet - not a verdict). The
  reviewer never merges.
- **3-attempt budget** per issue across the whole loop; a strict
  escalation list keeps the consequential decisions with the human.
- **Contact channel**: `notify send --severity <question|urgent|info>
  --message ... [--issue-identifier ...]` posts to a Discord webhook
  (`DISCORD_WEBHOOK_URL`), console fallback when unconfigured;
  `urgent` requires the webhook and stops all merges until answered.
  The comment on the issue is the durable record; the webhook is the
  doorbell.
- **Runtime profile** (`.vibe/config.toml`, version-controlled,
  escalation-listed): `smart-approve`, `outside_workdir = "deny"`
  (reads/writes/commands outside the repository are refused, not
  asked), `[tools.bash]` in `ask` mode with a minimal denylist
  (the only hard blocks: under the default `auto-approve` agent an
  allowlist is inert, and the denylist REPLACES the built-in
  interactive-commands list). Trust the folder once, after reviewing the file.
  On WSL2, clone inside the Linux filesystem, never `/mnt/c`.
- **Active CI wait**: `gh pr checks <N> --watch --fail-fast` blocks
  until CI concludes on the head (exit 0 green, nonzero red or
  pending), following the CURRENT head on re-push. Ending a session
  "waiting for CI" is forbidden; the watch runs to CI's conclusion
  (the session time budget is removed - owner directive of
  2026-12-09, issue #183).
- **Contact channel, superseded 2026-12-09** (owner directive of
  2026-12-09, chat, issues #181 and #183): the `notify send` clause
  above is retired with the tool (PR #182). GitHub is the whole
  channel: a structured comment on the item plus the `needs-human`
  label is both the durable record and the doorbell; the urgency is
  declared in the comment itself, and a declared urgency stops the
  merges until answered.
- **Budgets, superseded 2026-12-09** (owner directive of 2026-12-09,
  chat, issue #183): the 3-attempt budget above is removed, and
  with it every work limit - no session time budget, no turn count,
  no rework or fix-cycle cap. The single surviving bound is the
  reviewer session's reasoning-turn limit: a review is a bounded
  judgment task. A session that cannot finish ends in the honest
  blocked state; nothing spends a budget anymore.

## Consequences

- Correlated judgment is structurally reduced; every review is a fresh
  session; the review keeps its intelligence at zero API spend.
- The autonomous day no longer stalls on routine commands; the human is
  asked only for calls the classifier judges risky; the hard boundaries
  remain branch protections, WSL mounts and CI - never the classifier.
- The session is autonomous end to end: push, wait, review, merge.
- Negative: isolated context costs the reviewer author intent - by
  design; the working machine needs the Vibe CLI installed and signed
  in (a session that cannot start fails closed); the token now needs
  issues read/write; a misjudged call can still run (smart-approve
  reduces prompts, it does not limit access); new tool commands prompt
  until the profile is extended - an escalation, by design.
