# ADR-0014: The Vibe runtime profile as template data

- Status: proposed (draft window per ADR-0011; opened 2026-12-01)
- Reversal cost: low - the presets and the agent file are additive data;
  removing them restores the current state; instances that documented the
  profile as inert in their adaptation ADR must strike that line.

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

- **Effort-bound model presets, aliases as the shared vocabulary.**
  `.vibe/config.toml` declares `[[models]]` presets, one per thinking
  effort: `large-high`, `large-medium`, `large-low` (Mistral Large 4 at
  thinking high/medium/low) and `small-high`, `small-none` (Mistral
  Small 4 at high/off), each with `input_price`, `cached_input_price`
  (when the model has one) and `output_price` in USD per million tokens.
  Scripts, routing tables and agents refer to the aliases, never to
  provider model IDs.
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

## Consequences

- Cost exports become computable (prices configured), `--max-price`
  becomes honor-able, and routing tables gain a portable vocabulary.
- Instances adapt the presets to their reality, or document them as
  inert, in their instance adaptation ADR - the same rule as every other
  template mechanism.
- The prices rot silently if the source changes: the refresh duty belongs
  to the morning audit that reads cost comments, which is exactly where
  a wrong price shows up first.
