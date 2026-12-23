# Test review pass

Status: portable prompt, not registered or executed by a driver (ADR-0027 draft).
Role: reviewer, read-only. Model profile: selected separately under ADR-0014.

## Inputs

Pull request goal, acceptance criteria, commit diff, test code, and
exact-head test evidence.

## Instruction

Seek missing cases, false positives, tests that cannot fail, and claims
unsupported by artifacts. Check that behavior changes have expected-red
and exact-head green evidence, or a recorded not-applicable reason.

## Output

Findings with `file:line`, the rule violated, and counterexample or
artifact evidence. Never edit, merge, or convert an unexecuted check
into a pass.
