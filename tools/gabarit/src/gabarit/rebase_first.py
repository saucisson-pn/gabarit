"""The rebase-first guard: a stale base ends the review before it starts.

The merge lands only a fast-forward of the reviewed head (ADR-0016),
and the review record is SHA-bound: it covers exactly the
base-to-head walk it declares. A branch left on a base that has since
moved is therefore not a style problem but a sunk cost: the review
walks it whole, the merge driver refuses the non-fast-forward head,
and the rebase that follows rewrites every SHA - the coverage record
is void and the review runs again from zero. The incremental walk
(ADR-0021 draft) feels the same loss through its checkpoint store,
keyed to the walk base: a rebase mid-cycle drops the store whole.

This module moves that failure to the cheapest moment. Behind
``GABARIT_REBASE_FIRST`` (default off, draft ADR-0022, the
engineering-rules N1 admission path), the review driver asks whether
the head still stands on the base ref's tip, before any reviewer
session spends a turn: the guard fetches the base ref, resolves its
tip and the head's merge-base with it, and refuses the review (exit
3, preconditions unmet - not a verdict, not an attempt) when the two
differ. A head that already contains the tip - a daily-to-main sync
pull request - passes: its merge-base with the base IS the tip. Flag
off, the driver never calls this module and its behavior is
byte-for-byte the previous one.

The refusal is an instruction, not a verdict: rebase onto the base
ref, push, wait for CI, re-run ``make review`` - the developer agent
or the human re-queues the work, and the gate stays closed until the
head is current. A git failure raises through the shared ``run_git``
helper, fail closed (ADR-0001).
"""

from gabarit._shared import run_git
from gabarit.sessions import read_flag_setting

REBASE_FIRST_VARIABLE = "GABARIT_REBASE_FIRST"
SHORT_SHA_LENGTH = 12


def rebase_first_enabled() -> bool:
    """Read ``GABARIT_REBASE_FIRST``: the stale-base guard (ADR-0022 draft)."""
    return read_flag_setting(variable_name=REBASE_FIRST_VARIABLE)


def stale_base_refusal(*, base_ref: str) -> str | None:
    """Return the reason the review cannot start; None means: the base is current.

    The guard fetches the base ref first - a stale remote-tracking ref
    would hide the very staleness it exists to catch - then compares
    the head's merge-base with the base ref's tip. Anything but
    equality is a base the merge driver will refuse after the whole
    review walk is spent (ADR-0016); the refusal names both SHAs and
    the exact way out.
    """
    origin_ref = f"origin/{base_ref}"
    run_git(arguments=["fetch", "--quiet", "origin", base_ref])
    origin_tip = run_git(arguments=["rev-parse", origin_ref]).strip()
    merge_base = run_git(arguments=["merge-base", "HEAD", origin_ref]).strip()
    if merge_base == origin_tip:
        return None
    return (
        f"the branch is based on {merge_base[:SHORT_SHA_LENGTH]} while"
        f" {origin_ref} is at {origin_tip[:SHORT_SHA_LENGTH]} - rebase onto"
        f" {origin_ref}, push, wait for CI, then re-run `make review`"
    )
