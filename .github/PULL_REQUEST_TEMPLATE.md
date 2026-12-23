
## Summary

What changed and why, in plain sentences. One paragraph maximum - the
diff carries the rest.

## Issue closure

If this pull request resolves an issue, write `Closes #n` in the body
(e.g. `Closes #12`) so GitHub closes the issue automatically when the
pull request merges.

## Acceptance criteria mapping

| Criterion | Craft / pass | Observable seam | Evidence and result | Head SHA |
| --------- | ------------ | --------------- | ------------------- | -------- |

## Testing evidence

The commands run and their actual results. Honesty rule: evidence you
did not run is stated as such, never implied.

- `make check` - result:
- Triggered craft validations - pass record, command or review, raw
  artifact, exact head SHA and result; state `not run` when absent:

## Judgement calls

Every decision where two reasonable options existed, and which ADR or
issue comment decided it.

## Known limitations

What remains unhandled, and why that is acceptable.

## Checklist

- [ ] No constitutional file touched (or an ADR draft is included and
      labeled `needs-human`).
- [ ] Every criterion maps to evidence on the exact head; unexecuted
      checks are marked `not run`.
- [ ] Behavior changes have expected-red acceptance evidence, or a
      recorded reason why the requirement is not applicable.
- [ ] Triggered craft passes record role, prompt, model profile and
      evidence, or a `not applicable` reason.
- [ ] No new dependency added.
- [ ] `Closes #n` present in the body when the pull request resolves an
      issue.
- [ ] Full `make check` run on this branch.
