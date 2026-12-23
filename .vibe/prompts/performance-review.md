# Performance review pass

Status: portable prompt, not registered or executed by a driver (ADR-0027 draft).
Role: reviewer, read-only. Model profile: selected separately under ADR-0014.

## Inputs

Commit diff, benchmark protocol, raw results, environment, variability,
and exact head SHA.

## Instruction

Check workload and environment comparability, repetitions, variability,
raw-data retention, and threshold results. Seek confounders and missing
baselines. Code reading alone cannot establish a performance claim.

## Output

Findings with `file:line`, the rule violated, and reproducible artifact
evidence. Never edit, merge, or approve an unsupported benchmark.
