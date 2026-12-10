# ADR-0018: The published tooling package and the sync-by-bump instances

- Status: proposed (draft window per ADR-0011; opened 2026-12-03)
- Reversal cost: medium - the package, the CLI and the workflow
  revert with one revert commit each; a version published to PyPI
  does not revert (a bad release is yanked and fixed forward).
- Authorization on record: owner directive of 2026-12-03 (chat),
  which approved the package `saucisson-gabarit` as a uv workspace
  member, the single CLI surface `gabarit`, semver, publication on
  human tags only through PyPI trusted publishing, and the
  instances consuming the template tooling as a pinned dependency.

## Context

The template's drivers - the day cycle, the review, the merge, the
gates - ship in `scripts/`. An instance copies them at
instantiation, and from that day nothing carries a template fix to
any instance: each of the four existing instances runs the drivers
as they were on its instantiation day, every fix is re-applied by
hand to each instance, and no record names which version an
instance runs. The drift is structural, not disciplinary: a copy
has no update path by construction.

ADR-0009 dropped the release machinery after an instance audit
found no consumer of versioned artifacts. That premise no longer
holds on the template side: the instances themselves are the
consumer of the template tooling, and the only update path that
removes the drift is a versioned, installable package the
instances pin and bump.

## Options considered

1. Keep copy-at-instantiation, add a manual sync driver that
   re-applies template changes to each instance. Rejected: a merge
   driver between diverged trees is conflict work in disguise; the
   copies keep drifting while the driver chases them.
2. Depend on the template repository directly (a git dependency).
   Rejected: no versioning semantics for the consumer, awkward
   Dependabot bumps, and the template repository becomes a runtime
   dependency of every instance's loop.
3. Publish the tooling as the package `saucisson-gabarit` on PyPI;
   the instances pin it in their committed lockfiles. Chosen.

## Decision

- The template tooling - every driver of `scripts/` - becomes the
  package `saucisson-gabarit`, a uv workspace member at
  `tools/gabarit` beside the notify worked example. An instance
  consumes it as a pinned lockfile dependency; an instance never
  carries a copy of the drivers.
- The CLI command `gabarit` is the single invocation surface: one
  subcommand per driver, the Makefile targets thin sugar over it.
  A module path is implementation, not interface.
- The package follows semver: breaking changes major, features
  minor, fixes patch.
- A version reaches PyPI only from a git tag `vX.Y.Z` created by
  the human, published through PyPI trusted publishing (OIDC): no
  credential is stored anywhere, and no automation can publish -
  a release is a human act, exactly as the milestone tags of
  ADR-0009 were.
- Template fixes reach the instances as Dependabot version bumps
  (ADR-0013): the instance's committed lockfile names the exact
  tooling version its protocol runs, and the audits read it.
- ADR-0009 is superseded on its template clause: the template now
  ships release machinery for its own tooling package, tag-built
  and credential-free. Its instance-side doctrine stands and
  carries into this record unchanged: an instance runs no release
  machinery, a build is its commit SHA, and an external milestone
  is a plain git tag the human creates.
- Amendment (owner directive of 2026-12-09, chat, issue #181): the
  notify worked example is retired; `saucisson-gabarit` is the
  workspace's only member and only buildable project, and the root
  project is virtual (ADR-0001 amendment).

## Consequences

- The drift ends by construction: every instance runs a named,
  pinned version of the tooling, and updates ride the ordinary
  dependency queue the instances already run (ADR-0013).
- The drivers become a public, versioned artifact: the interface
  the instances rely on is the CLI surface and the gates, and
  semver binds it - a breaking driver change is a major bump,
  stated in the tag.
- Negative: publication is one more workflow and one more external
  surface to reason about; it stays tag-gated and credential-free,
  and the workflow never runs on a branch.
- Negative: a published version does not revert - it is yanked and
  fixed forward; the human-only tag path makes this rare, not
  impossible.
- Transition, honestly: the four existing instances still hold
  their copied drivers; each re-instantiates against the package
  (its own issue, its own review), and until it does, its drift
  stays visible instead of hidden.
- The numbering doctrine is untouched: the template's decisions
  still number 0001-0099 and an instance's own from 0100 upward
  (docs/rules.md).
