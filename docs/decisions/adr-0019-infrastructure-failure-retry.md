# ADR-0019: One automatic retry when a session dies of a provider-side failure

- Status: draft (draft window per ADR-0011; opened 2026-12-05;
  amended 2026-12-09 for the unified loop - owner directive, chat,
  issue #186)
- Reversal cost: low - the retry is one flag (`GABARIT_INFRA_RETRY`,
  default off) over the loop glue; turning the flag off restores the
  ADR-0015 rule exactly. Removing the machinery later is one revert
  of the implementing PR.
- Backing issue: #118 (carries `needs-human` until this draft is
  accepted, per the ADR-0011 driver step).

## Context

A transient provider-side failure (api.mistral.ai answering a 520
through Cloudflare, observed 2026-12-04 21:48 UTC on
saucisson-pn/petrichor) aborts a headless session mid-flight: the CLI
exits nonzero, no cost export is written, and on a day loop the
reference is already consumed when the session starts - so the
verdict posts, the item stays claimed, and the human must notice,
un-claim and re-reference by hand. The same one-session-then-done
design burned a reference earlier the same day on
saucisson-pn/layered-data for a deterministic routing crash (issue
#111). ADR-0015 made "one reference buys exactly one session,
whatever the verdict" absolute; issue #118 asks whether a
provider-side infrastructure failure should be treated differently
from a work verdict.

## Options considered

1. Status quo: the retry stays a human act. Rejected as the default:
   every transient blip on every parallel loop costs a manual
   re-queue, and the work usually survives in git - the loss is
   orchestration friction, paid by the human on every blip.
2. One automatic retry when the failure is infrastructure-side
   (chosen, behind a flag, default off): the loop re-queues the
   reference once when the cost export's stop reason is
   `infrastructure_failure`, or when the session exits nonzero with
   no export at all (a mid-flight crash leaves none). Capped at one
   retry per reference, persisted so a restart cannot double-retry;
   both attempts are named in the verdict. Bounded risk: a
   deterministic failure (issue #111's routing crash) wastes one
   extra session, then parks.
3. The retry belongs below the template: the CLI or the provider
   layer rides out 5xx blips. Out of the template's control; listed
   for completeness.

## Decision

- When `GABARIT_INFRA_RETRY` is explicitly on, the loops re-queue a
  reference once on an infrastructure-side failure, capped at one
  retry per reference: the day loop (ADR-0015) and the night
  explicit directive (ADR-0007, `ISSUES="..."`) are the paths that
  carry references. The auto-discovered night mode has no reference
  to re-queue - its claim label plus the morning audit already cover
  a crashed session - and is unchanged.
- Amendment (owner directive of 2026-12-09, chat, issues #179 and
  #186): the paths named above are gone - the unified loop
  (`make loop`, ADR-0007 as amended) is the one path that carries
  references, and the retry applies to its references. The cap
  persists in `.loop/retried-references.json`; the `.day/` path and
  the night's in-memory shape died with the loops that owned them.
- An infrastructure failure is exactly: the session's cost export
  names `infrastructure_failure` as its stop reason, OR the session
  exited nonzero without writing any export. A session that produced
  an export carries a verdict, even a red one - that is work, never
  an infrastructure failure.
- The cap persists: retried references land in
  `.day/retried-references.json` on the day loop, so a restart never
  grants a second retry; the night loop caps in-memory per run.
- Both attempts are named in the verdict (control-issue comment and
  journal line): the failure stays on the record, not hidden by the
  retry.
- Default OFF: the feature ships behind the flag (engineering-rules
  N1) and this ADR merges in draft status; ADR-0015's "one reference
  buys exactly one session, whatever the verdict" remains the rule
  in force until the human accepts this draft.

## Consequences

- A transient provider blip costs one extra session, automatically,
  once - the bounded version of the fix; a deterministic failure
  wastes exactly that one extra session and then parks for the
  morning audit.
- The verdict record grows an attempts line when a retry happened -
  slightly more to read, and the failure is never silent.
- Negative: the flag is one more knob on the loops; with it off
  (the default) nothing changes, and ADR-0015's absolute rule stands.
