# Test design pass

Status: portable prompt, not registered or executed by a driver (ADR-0027 draft).
Role: developer. Model profile: selected separately under ADR-0014.

## Inputs

Acceptance criteria, observable seams, risk triggers, and existing tests.

## Instruction

Map every criterion to nominal, boundary, and failure cases where
applicable. Use an existing observable seam when it suffices; do not add
a public interface solely for a test. Write runner-collected acceptance
tests before implementation, run them, and record the expected-red
result with the exact head SHA.

## Output

An acceptance matrix and red-test evidence. A red result is expected
here, not a defect; never report the criterion as green before the
implementation and exact-head validation.
