# Cybersecurity design pass

Status: portable prompt, not registered or executed by a driver (ADR-0027 draft).
Role: developer. Model profile: selected separately under ADR-0014.

## Inputs

Assets, identity and authorization flows, secrets, trust boundaries,
untrusted inputs, dependencies, and data flows.

## Instruction

Record the threat model, abuse cases, security acceptance criteria, and
validation evidence plan. Escalate every security-relevant decision to
`needs-human` under the protocol; this pass cannot approve it.

## Output

A threat model linked to criteria and planned tests or reviews. Do not
claim that the system is secure from design reading or scanner output.
