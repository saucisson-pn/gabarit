# ADR-0028: Mistral 5 Flash everywhere except mechanical

- Status: draft (draft window per ADR-0011; opened 2027-01-01)
- Reversal cost: low - the change is data in `.vibe/config.toml`,
  `.vibe/routing.toml` and `.vibe/agents/reviewer.toml`; reversal is one
  revert commit restoring the Large 4 reviewer presets.
- Authorization on record: owner directive of 2027-01-01 (chat): use
  Mistral 5 Flash everywhere except the mechanical role, in the template
  and in Vibe Code sessions by default, and carry the change through a
  version-bumped release of `saucisson-gabarit`.

## Context

ADR-0014 pinned the three reviewer roles (commit, PR, interactive) to
Mistral Large 4 for rule A8: the reviewer of a consequential change runs a
different model family than the developer, decorrelating the systematic
errors of generator and judge. The developer family already ran on
Mistral 5 Flash (architect/researcher max, developer/rework high), which
undercuts Large 4 on price per million tokens ($0.21/$0.025/$0.60 vs
$0.70/$0.07/$2.10). Separately, the project-level `.vibe/config.toml`
carried `default_agent = "auto-approve"`, which Vibe ignores there - only
the user config, the organization config, or `VIBE_DEFAULT_APPROVAL_POLICY`
can set `default_approval_policy` - so every session warned.

## Options considered

1. Keep reviewers on Large 4 for A8. Rejected by the owner directive:
   the price gap and the Flash family's reasoning quality at high/max were
   judged to outweigh the decorrelation, and A8's value is asserted, not
   measured.
2. Move only some reviewer roles to Flash. Rejected: a mixed reviewer
   fleet reintroduces the cost cliff exactly where reviews are most
   frequent, without a principled split.
3. Move every non-mechanical role to Mistral 5 Flash and suspend A8,
   keeping `REVIEWER_MODEL` as the escape hatch. Chosen.

## Decision

- Every role alias in `.vibe/config.toml` except `mechanical` binds
  `mistral-5-flash`. Flash accepts low/high/max and no medium, so
  `reviewer-commit` and `reviewer-interactive` map their old medium to
  `low` (the cheap tier); `reviewer-pr` stays `high`.
- Rule A8 (engineering-rules) is suspended for reviewer sessions while this
  ADR stands: developer and reviewer share the Flash family.
  `REVIEWER_MODEL` still overrides both scripted reviewer roles and may
  name a different family for consequential changes; the override duty to
  preserve A8 becomes a recommendation, not a rule, until this ADR is
  accepted or rejected.
- The project `.vibe/config.toml` no longer sets `default_agent` /
  `default_approval_policy` (Vibe ignores it there and warns); the
  auto-approve policy lives in the user config `~/.vibe/config.toml`, which
  is one of the honored locations. The project file keeps
  `outside_workdir` and the bash denylist.
- The user-level `~/.vibe/config.toml` and `~/.vibe/routing.toml` mirror
  the same doctrine: Flash presets (`flash-max`, `flash-high`, `flash-low`),
  `balanced`/`core` route to Flash, `mechanical` stays on Small 4, so Vibe
  Code sessions default to Flash.
- Re-benchmark duty: re-run the review benchmark that chose commit-medium
  on Large 4 against Flash low, and re-check prices on the next pricing
  refresh (2026-12-20 data).

## Consequences

- Positive: one model family to operate and price; reviewer sessions cost
  roughly a third of Large 4 per million tokens on input and output.
- Negative: generator and judge now share a family, so correlated failure
  modes are possible on consequential changes; the mitigation is the
  `REVIEWER_MODEL` override naming a different family, or rejecting this
  ADR after the draft window.
- Negative: commit/interactive reviews drop from medium to low effort
  (Flash has no medium); the 2026-12 benchmark does not transfer across
  families and must be re-run.
- The `default_approval_policy` warning on project load disappears; the
  effective policy is unchanged because the user config already carried
  it.
