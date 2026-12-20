# ADR-0014: The Vibe runtime profile as template data

- Status: proposed (draft window per ADR-0011; opened 2026-12-01)
- Reversal cost: low - restoring the previous presets and routing data
  reverses the model choice; instances that documented the profile as
  inert in their adaptation ADR must strike that line.

## Context

`.vibe/config.toml` is the session runtime profile (ADR-0006): it carries the
default agent and the bash allowlist, but no `[[models]]` presets. Three
consequences follow. The CLI cannot compute a run's cost or honor
`--max-price`, because no model prices are configured. Scripts and routing
tables have no stable name to refer to a model with, because aliases do not
exist. And the model choice is per-machine user state instead of template
data, so instances inherit no standard vocabulary to adapt. The included
Vibe Code budget of the organization is consumed every night with no
per-item visibility (see the cost-trace issue), and any future routing
needs both prices (to be meaningful) and aliases (to be portable).

## Decision

- **Role-bound model presets, aliases as the shared vocabulary.**
  `.vibe/config.toml` declares `[[models]]` presets named for the work:
  `architect`, `developer`, `researcher`, `rework`, `reviewer-commit`,
  `reviewer-pr`, `reviewer-interactive` and `mechanical`. Each binds one
  model and thinking value and carries input, cached-input (when published)
  and output prices in USD per million tokens. Scripts, routing tables and
  agents use aliases, never provider IDs. Flash serves architect, developer,
  researcher and rework; Small 4 serves mechanical; Large 4 reviewers preserve
  A8 family diversity. Thinking is architect/researcher `max`, developer/rework
  `high`, reviewer-commit/interactive `medium`, reviewer-pr `high` (Large 4 has
  no `max`). Researcher is portable; this template has no research driver.
- **Prices are data with a refresh duty.** They are mirrored from
  https://docs.mistral.ai/inference/pricing with the retrieval date in a
  comment beside them. A price change at the source is a routine commit
  here, not an ADR; the date comment is the audit's pointer.
- **Verification before the first run.** The `name` values must match the
  provider's current model IDs; the CLI's model list (`/model`) on the
  machine is authoritative. An export's field names (`export.json` of a
  programmatic run) are likewise confirmed on the first run.
- **A read-only reviewer agent for interactive use.** `.vibe/agents/reviewer.toml`
  disables `edit` and `write_file`: the reviewer contract of ADR-0006
  ("never merges, never modifies code") becomes mechanically enforced for
  human-run review sessions in the repository. The scripted reviewer keeps
  its empty-directory isolation and never loads this file.
- **Deferred until verified.** `compaction_model` (point the summarizer at
  the cheap preset) and an explicit `auto_compact_threshold` are wanted but
  their exact TOML shape must be confirmed against the CLI configuration
  reference on the machine first; they land as a follow-up change, not as
  a guess in this one.
- Amendment (2026-12-09, second residue sweep, issues #183 and #185):
  the loop runs unattended overnight and over the day (ADR-0007), so
  the organization's budget is consumed by the loop's sessions, not
  only "every night"; and the price refresh duty belongs to the
  end-of-day audit - the audit's name follows the protocol's step 4.
- Amendment (2026-12-20, PR #225): routes are `architect` for hard items,
  `developer` by default and `mechanical` for chores. The optional
  `[rework] profile = "rework"` routes history re-carving; an absent table
  leaves it unrouted.
  Review routing separates `commit_profile = "reviewer-commit"` from
  `composition_profile = "reviewer-pr"`, with `core_profile` fallback.
  Batch/birth reviews use commit; `REVIEWER_MODEL` overrides both roles;
  all-mechanical surfaces share `mechanical`. The report, posted comment and
  review context record both models. Commit `medium` keeps the existing
  benchmark; composition `high` is a quality judgement. Flash list rates
  ($0.21/$0.025/$0.60) undercut Large 4 ($0.70/$0.07/$2.10) per million
  input/cached-input/output tokens (retrieved 2026-12-20); reasoning tokens
  are unbenchmarked, so no invoice saving is claimed.

## Consequences

- Cost exports become computable (prices configured), `--max-price`
  becomes honor-able, and routing tables gain a portable vocabulary.
- Instances adapt the presets to their reality, or document them as
  inert, in their instance adaptation ADR - the same rule as every other
  template mechanism.
- The prices rot silently if the source changes: the refresh duty belongs
  to the morning audit that reads cost comments, which is exactly where
  a wrong price shows up first.
