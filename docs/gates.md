# Gate catalog, flavors and shared data formats

This document specifies the gates an agent-led repository of this
family can run, their per-environment flavors, and the data
formats every flavor shares. Gate activation per repository lives
in `gates.yaml` at the root (ADR-0012): environments, enable
state, flavor, parameters. A disabled gate in `gates.yaml` must
carry its reason (and, outside the template's own bootstrap, an
ADR reference); this catalog lists disabled gates with their
reasons so silence never masquerades as green.

The environments are python, react and rust. An instance declares
any subset, and may declare several (a rust domain behind a react
front, for example). Flavors live under `tools/gates/<env>/`;
python gates run through the existing `gabarit` drivers unless a
reason exists to split them.

## Catalog

| Gate id | Flavor(s) | Tier | What it enforces |
| ------- | --------- | ---- | ---------------- |
| english-only | agnostic | fast | G4: repository artifacts are English; argued exceptions live in `french-allowlist.txt` |
| adr-sequence | agnostic | fast | Decision series unique and gap-free (docs/rules.md) |
| ruff-lint | agnostic | fast | Lint (python ecosystem, CI step) |
| ruff-format | agnostic | fast | Format check (python ecosystem) |
| mypy-strict | python | fast | Strict static typing of the package and tools |
| import-linter-onion | python | fast | The onion import contract |
| gitleaks | agnostic | full | No secrets in history |
| pip-audit | python | full | Lockfile dependency audit (OSV) |
| n2-license | python | full | N2: dependency licenses are all allowed |
| n2-license-node | react | full | Same, from `package-lock.json` |
| platform-pin-verify | python | full | ADR-0010: blobs byte-match the registry pin |
| root-inventory | agnostic | fast | ADR-0012: root equals `allowed-root.txt` |
| conflict-markers | agnostic | fast | No conflict markers in the tracked files; failures name file:line |

`n2-license-node` is the reference implementation of a non-python
flavor: zero dependency (`node tools/gates/react/n2_license.mjs`),
reads `package-lock.json` (lockfileVersion 2 or 3), normalizes
license expressions the way the registry does, compares against
`license-allowlist.txt`, and exits 1 naming the offenders.
`rust` flavors (cargo-audit, cargo-deny style) land with the first
rust instance, which owns their ADR (>= 0100).

## Tiers and the local runner

The catalog rows declare a tier. The fast tier gathers the
seconds-cheap gates (english-only, adr-sequence, ruff-lint,
ruff-format, mypy-strict, import-linter-onion, root-inventory,
conflict-markers); the full tier is every activated gate, the
slow ones included (pytest-coverage-floor, gitleaks, pip-audit,
the license gates). A disabled gate has no tier: it never runs.

`gabarit gates` runs the catalog on the machine the session works
on (issue #191): `make check-fast` between pushes, `make gates` on
the pre-push state, and CI replays the same fast tier through the
same entrypoint. The runner reads `gates.yaml` by line scan (the
adr_sequence.py precedent), honors the per-row override keys
`command:`, `requires:`, `timeout:` and `tier:`, and classifies
each gate:

- `green`: the driver exited 0;
- `red`: the driver failed or timed out - the run fails, whatever
  the unavailable ones say;
- `unavailable`: the machine cannot run the gate (a required tool
  is missing, an undeclared flavor, no runner default). The run
  can still exit green: a loud waiver, never silence. The sessions
  name every unavailable gate in their worklog cards; the review
  judges the waiver (ADR-0006: the review never substitutes for a
  failing gate, and never conjures a green it did not see).

A tier that attempts nothing is a protocol failure: silence is
not green.

### The run record (.gates/last-run.json)

Every run writes `.gates/last-run.json` (gitignored since
the docs commit below: `.gitignore` carries `.gates/`), with the
tier, the head SHA the run attests, and one entry per attempted
gate: `gate_id`, `tier`, `flavor`, `status`, `duration_seconds`,
`detail`. review.py carries the record into the review bundle when
it attests the head under review, so the review sees what the
local machine actually ran: the machine gate's testimony travels
with the work, and CI remains the replay.

## Shared data formats

### license-allowlist.txt

Bare SPDX identifiers, one per line, sorted. Comment lines start
with `#`; blank lines are ignored. Every license-gate flavor
(python, node, later rust) consumes this same file, so the
admission judgment lives in one place per repository. When the
platform registry hosts a shared allowlist, the file becomes the
pin-synced copy (ADR-0010).

### french-allowlist.txt

Bare relative POSIX paths, one per line, sorted. Comment lines start
with `#`; blank lines are ignored. The english-only gate skips each
listed file in the whole-scope scan; the commit-subject shape never
reads the file. The file is absent by default: an instance commits it
only to argue a deliberate exception (a bilingual reference table,
for example) in its own pull request - the license-allowlist
precedent: the allowed set is configuration, not constitution. A
present but unreadable file fails the gate closed as a protocol
failure.

### platform-lock.txt

The instance's contract with the platform registry (ADR-0010).
Format:

    pin: <registry commit sha>
    <domain>: <space-separated globs the instance consumes>

One `pin` line, then one line per consumed domain. The verify gate
fetches the registry at `pin`, resolves the globs, and checks that
every blob the instance carries is byte-identical to the registry's
at that commit. A pin-sync pull request touches only this file,
`gates.yaml` and the blob manifest; it is the single auto-merge
class (ADR-0010).

### allowed-root.txt

Bare top-level names, one per line. Comment lines start with `#`.
The root-inventory gate compares the tracked top-level entries
against this list and fails on anything unknown (ADR-0012, with
the `*Zone.Identifier` gitignore rule keeping Windows
alternate-data-stream artifacts out entirely).

## Catalog duty

This catalog lists, verbatim from `gates.yaml`: every disabled gate
with its reason, and every enabled gate that did not run (with
why).

Currently disabled in `gates.yaml`: pytest-coverage-floor - the floor
applies to an instance's product code; the template's drivers carry the
gate's spirit through their suites and the mutation score instead
(ADR-0004 amendment of 2026-12-09, issue #181). Coverage stays reported
on every run. This is a documentation obligation on the catalog, not a new
gate and not a report driver. The run record carries the same
duty to the review: every gate the local runner reports
unavailable is named with its reason in the session's worklog
card (issue #191).
