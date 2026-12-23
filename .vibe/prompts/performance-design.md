# Performance design pass

Status: portable prompt, not registered or executed by a driver (ADR-0027 draft).
Role: developer. Model profile: selected separately under ADR-0014.

## Inputs

Workload, baseline, service objectives, metrics, environment, and cost
constraints.

## Instruction

Define a reproducible benchmark protocol: dataset, warm-up, repetitions,
environment, raw measurements, variability, comparison method, and
acceptance thresholds. Record a missing baseline instead of inventing one.

## Output

The protocol and planned evidence on an exact head SHA. Do not claim an
improvement or regression before reproducible measurements exist.
