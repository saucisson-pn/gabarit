# Rules and review checklist

This document records the architecture and style rules of the project,
and the binary checklist the reviewer applies to every diff. It is
**constitutional**: changing it requires a human decision (see
`docs/decisions/README.md`). The reasoning behind every rule is in the
ADRs referenced throughout.

The agent-era engineering rules - the token economics, the typing and
abstraction doctrine, the test doctrine, durable data, review
allocation and the unattended loop - are `docs/engineering-rules.md`
(ADR-0008). Where the two documents overlap, that document governs.

The rules are **language- and tool-agnostic**: they bind any instance
of the template, in whatever language it builds its product. The
concrete tools enforcing them in this repository (Ruff, mypy, pytest,
import-linter - all for the Python tools shipped here) are the worked
example; an instance in another language applies the same rules with
its community's equivalent tools.

## Repository layout

Every directory has exactly one job:

```text
tools/gabarit/ the drivers package: the loop and the review orchestration (ADR-0018)
tools/gates/  per-environment gate flavors (ADR-0012)
docs/         constitutional documents and ADRs
```

The template ships **no product code**. An instance's product code is
created per instance, in the language's conventional source layout (for
a Python instance: `src/`), under the same rules as the tools. The rule
itself: **long-lived utilities live in `tools/`, each self-contained;
the product lives in its own directory.** A new top-level directory is
an ADR-worthy decision, not a convenience.

## The onion, data-first

Every application an instance builds from this template is organized
in layers with a single dependency direction: inward, toward the
data. The template itself ships no application, only drivers; an
instance's product code is the first application these rules bind.

```text
┌─────────────────────────────────────────────┐
│ main (composition root)                     │  wires everything, configures logging
│  ┌───────────────────────────────────────┐  │
│  │ infrastructure (adapters)             │  │  console, network, future I/O
│  │  ┌─────────────────────────────────┐  │  │
│  │  │ services (pure logic)           │  │  │  orchestration, ports
│  │  │  ┌───────────────────────────┐  │  │  │
│  │  │  │ models (domain language)  │  │  │  │  validated data, errors, settings
│  │  │  └───────────────────────────┘  │  │  │
│  │  └─────────────────────────────────┘  │  │
│  └───────────────────────────────────────┘  │
└─────────────────────────────────────────────┘
```

The rule, enforced mechanically (for the Python tools: import-linter,
`make imports`):

> **A layer may only import from layers strictly inside it.** `models`
> imports nothing from the application. `services` imports `models`.
> `infrastructure` imports `services` (its ports) and `models`.
> `main` imports everything - and is the only layer that may do so.

```python
# Valid: services depending on models and its own ports.
from myapp.models.order import OrderRequest
from myapp.services.ports import OrderDispatcher

# Invalid: models importing a service (outward dependency).
from myapp.services.orders import dispatch_order  # never
```

| Layer            | Contains                                          | Must never contain             |
| ---------------- | ------------------------------------------------- | ------------------------------ |
| `models`         | Validated data records, enums, domain types, errors, settings | I/O, business orchestration  |
| `services`       | Pure functions, ports, orchestration              | I/O, adapter construction, config |
| `infrastructure` | Adapters implementing ports (console, network)     | Business decisions, domain rules |
| `main`           | Composition root, CLI, logging configuration      | Business logic, adapters' logic |

### Adding a new adapter

1. Add the payload/domain records to `models` if the channel has a
   contract.
2. Extend the port and any outcome records if needed.
3. Implement the port in the `infrastructure` package.
4. Wire the selection in the composition root only.

No service changes: the port absorbs the difference. That is the point
of the onion.

## Style rules

- **All development artifacts are in English**: identifiers, comments,
  docstrings, commit messages, pull requests, issues and documents.
  Prose in any other language is a review finding.
- **Named parameters everywhere** (keyword-only where the language
  supports it), except the self/this exception and a single obvious
  primitive. Call sites must read like named assignments.
- **No abbreviations.** Exceptions: `id`, `url`, `http`.
- **Named constants** at module top, in the language's constant
  convention. No magic literals inline.
- **Linear over decomposed.** Prefer a longer, readable, flat function
  over arbitrary extraction. Extract only when the block is reused at
  least twice or carries a name-worthy intention of its own.
- Complexity budget ≤ 10, nesting depth ≤ 4.
- Docstrings on every public callable.
- Conventional Commits, enforced by review; no release machinery -
  a build is its commit SHA, an external milestone is a plain git
  tag (ADR-0018).

## Typing rules

- One **reference type checker**, strict profile, in pre-commit and CI;
  its verdict is the truth. Any dynamic/unchecked escape requires an
  inline comment justifying it.
- Domain primitives are distinct types: `IssueIdentifier`, `MessageText`.
  A bare string at a boundary is a review finding.
- Closed sets are enumerated types (with behavior) or literal unions
  (bare data); pattern matching with an exhaustiveness guard guarantees
  every case is handled at check time.
- Variant data uses discriminated unions with an explicit discriminator.
- Prefer type-guard functions that narrow, over bare boolean checks.

## HTTP APIs

When an instance exposes an HTTP API: REST over HTTP/JSON, resource-
oriented URLs, standard verb semantics, truthful status codes, typed
error payloads, pagination on list endpoints, standard authentication
schemes, explicit versioning, and a contract document (OpenAPI or
equivalent) kept with the code and reviewed. Full rules in
`docs/decisions/adr-0003-typing-logging-and-apis.md`.

## Logging contract

Logs replace comments: a `DEBUG` event narrates the section it
documents, and that narration is asserted by tests - it cannot rot
like a comment.

| Level     | Meaning                                                     |
| --------- | ----------------------------------------------------------- |
| `DEBUG`   | Quotation of what the code is doing (executable comments)   |
| `INFO`    | Business milestones (delivered, started, completed)         |
| `WARNING` | Recovered fallbacks, rejected payloads                      |
| `ERROR`   | Failures with full structured context                        |

- Structured events with **named fields** only - never positional
  format strings.
- Never log secrets; secrets stay in masked/protected settings types.
- Rendering: JSON in production, console locally - configured **only
  in the composition root**.
- Direct stdout/stderr writes are banned outside entry points and
  the `gabarit` drivers.

## Decisions

Every non-obvious choice has an ADR in `docs/decisions/`. The index
and the process are documented in `docs/decisions/README.md`. The
numbering follows the repository role, and the adr-sequence gate
enforces it: the template carries only template decisions, numbered
0001-0099 and contiguous from 0001; a project instantiated from it
commits only its own decisions, numbered from 0100 upward.

Admission follows ADR-0011: an ADR is admitted only if reversing it
next week would cost more than writing it today;
reversible-by-construction choices land as a worklog card with an
Alternative line. A draft states date-opened; acceptance (a driver
step) requires the seven-day window, no material change on the
domain, no open objection, a green implementation, and a reviewer
verdict of respected-in-code on the ADR's code anchors.

## The review checklist

Used by the reviewer agent for every pull request, and available to the
developer agent as a self-check before reporting work. **Every item is
binary**: yes or no, with `file:line` evidence for every "no" - and
every "no" is an error that blocks the merge. There is one finding
level: a rule worth keeping is an error, and a rule that would only
ever merit advice is not a rule - it leaves this checklist in a
pruning pass, it is never graded down (ADR-0026).

### 1. Architecture and imports

- [ ] All dependencies point strictly inward (`models` → nothing,
      `services` → `models`, `infrastructure` → inner layers, `main` → all).
- [ ] `models` contains no I/O, no orchestration.
- [ ] I/O happens only in `infrastructure` adapters, behind a port
      (the services layer's ports module).
- [ ] No adapter is constructed outside the composition root.
- [ ] The layering check (`make imports`) passes - no layer was added.

### 2. Style

- [ ] All new prose (comments, docstrings, commit message, documents)
      is in **English**.
- [ ] All parameters named/keyword-only (exceptions: `self`/`this`, single
      obvious primitive).
- [ ] No abbreviations (allowed: `id`, `url`, `http`).
- [ ] Every literal with meaning is a named constant.
- [ ] Functions are linear and flat: no arbitrary extraction; extracted
      blocks are reused ≥ 2× or intention-named.
- [ ] Complexity ≤ 10, nesting ≤ 4.
- [ ] Docstrings on public callables.

### 3. Typing

- [ ] Every signature fully annotated; the reference type checker's
      strict profile passes on the diff.
- [ ] Domain primitives are distinct types at boundaries - no bare
      string/integer for identifiers, messages, URLs.
- [ ] Closed sets: enumerated types or literal unions with an
      exhaustiveness guard on every match/switch.
- [ ] Variant data: discriminated unions with an explicit discriminator.
- [ ] No dynamic/unchecked escape without an inline justification comment.
- [ ] Narrowing uses type guards, not bare-boolean helpers.

### 4. Logging

- [ ] Every logical section narrates a `DEBUG` event (executable comment).
- [ ] All events use named fields, never positional format strings.
- [ ] No secret ever logged; credentials stay in protected settings types.
- [ ] No direct stdout/stderr write outside entry points and the `gabarit`
      drivers.
- [ ] No comment that merely repeats the code below it - it should have
      been a log event or a docstring.

### 5. Tests

- [ ] Every new behavior is covered by an assertion that **fails if the
      behavior regresses** (not just "executes without crashing"). Under
      R8 the review bundle excludes tests, so this item is judged on the
      bundle-visible files only - code and documents, never tests.
- [ ] Narration contract asserted: the service's key log events are pinned
      by tests.
- [ ] Domain logic has property tests (the suite's `property` tier).
- [ ] No test weakened or deleted to make CI pass.

### 6. HTTP APIs (when the diff exposes or changes one)

- [ ] URLs name resources, never actions; non-CRUD actions are explicit
      sub-resources.
- [ ] Verb semantics standard (GET safe/idempotent, PUT/DELETE idempotent);
      status codes truthful - no "200 with error inside".
- [ ] List endpoints paginate; unbounded responses are a finding.
- [ ] Errors are the documented typed payload, same shape everywhere.
- [ ] Authentication uses standard schemes; no secrets in URLs.
- [ ] The contract document (OpenAPI or equivalent) is updated with the
      code.

### 7. Security and autonomy

- [ ] No new dependency without an approved escalation, where the
      versioned allowlist of `docs/engineering-rules.md` (N2) counts
      as approval; until the allowlist file exists, everything
      escalates. Upgrading an existing dependency (patch, minor or
      major) needs no escalation (owner directive 2026-12-11,
      issue #202) but must pass the license gate and
      `pip-audit --strict` on the locked graph in CI.
- [ ] The worklog entry (`docs/worklog/<date>-pr-<N>.md`) is present
      in the pull request's file list - any commit on the branch
      carries it - and its title is coherent with the change; for a
      direct commit on `daily`, the entry follows
      `docs/worklog/_template.md`.
- [ ] No constitutional file touched: `AGENTS.md`, `docs/protocol.md`,
      `docs/rules.md`, `docs/decisions/`, lint/type/coverage
      configuration.
- [ ] Pull request under ~500 changed lines, or split proposed in the
      pull request body via `gh pr edit <N> --body-file ...` (the
      only body-update path).
- [ ] Every commit under ~500 changed lines, or its message declares
      a `Size-Exception: <reason>` trailer the evidence supports -
      and the exception covers one genuinely indivisible idea only:
      a big squashed commit is a finding, not an exception. It must be
      split into several meaningful smaller commits before the review
      runs, because one reviewer session over a huge squashed diff is
      not a tractable review.
      Test files (`tests/` trees) do not count toward the budget:
      the review covers code and documents only, never tests, so the
      count covers exactly the diff the reviewer session reads.
- [ ] Errors: typed domain errors, causes preserved, nothing swallowed.
- [ ] Conventional Commit message matching the actual change.
- [ ] Review-Fix commits (single `Review-Fix:` trailer, last commit of
      the walk) are exempt from one-idea-per-commit and are judged on
      traceability instead: every hunk must trace to a cited composition
      finding (report and finding index), and no hunk may exist outside
      them. Message-diff coherence still applies, against the trailer's
      claim.

### Verdict

Every finding is an error: a violation of a rule above, of an ADR, or
of the acceptance criteria - and every error blocks the merge
(ADR-0026). There is no severity ladder and no advisory tier: nothing
is graded down on the way to the merge. The reviewer never fixes code,
and never merges - the report ends with a recommendation only.

## The reviewer agent

The reviewer reviews; it never modifies code, never merges, and its
report is a recommendation - the merge decision belongs to the
codified criteria (`docs/protocol.md`), not to the reviewer.

### Context isolation

The reviewer works with **only**: the pull request goal (the PR
description, whose acceptance-criteria mapping is the spec), one
commit at a time - that commit's own message and that commit's diff,
one session per commit - this document, and the ADRs. It is **forbidden** from
consuming the developer's reasoning: no session transcripts, no design
chat, no "what the author meant". Judging the diff against the rules -
not the author's intent against their own hopes - is what makes the
review independent. For consequential changes, the reviewer should be a
**different model family** than the developer.

One exception closes the walk (engineering rule H5): after every
per-commit session, one **composition-pass session** sees the whole
sequence - the commit walk, the per-commit findings, and the whole
base-to-head diff. It may supersede a per-commit finding the head
dissolves, citing the head evidence that dissolves it; a superseded
finding stays listed, on the record, and stops counting toward the
merge gate. A supersession the walk cannot resolve is a warning under
which the finding stands - fail closed, never a silent pass. The
composition session consumes the developer's reasoning as little as
any other: everything it sees comes from the repository.

### Method: seek counterexamples

Do not rate quality ("looks good"). For each acceptance criterion and
each checklist item, try to construct a failing case:

- What input breaks this function?
- What change would make the project's type checker or linter complain
  but pass here?
- Which assertion would catch a regression of this behavior - is it
  actually present?
- Is a narrating log event asserted anywhere, or can it silently vanish?

A finding you cannot attach to `file:line` evidence is not a finding.

### Report format

Structured, binary, one level. Each finding: `file:line`, the rule
violated, and the counterexample or evidence. A finding without a rule
to cite is not a finding: if the problem is real, the driver raises it
as an issue - the bug channel - and it never gates the merge
(ADR-0026). The report ends with the finding count and a one-line
recommendation. A checklist item too vague to evidence is a defect of
this document, not of the diff: the pruning pass owns it. One comment
is posted per review run; the latest is authoritative. Pull request
labels never enter the review: report exactly what you find. A finding
has no override in the protocol - if the human overrules one, the human
merges, on the record, outside the agent loop.

### Launch mechanics

The reviewer is launched **locally**, by the developer agent, as one
**headless Vibe Code session per commit**: `make review PR=N` builds
one bundle per commit of the pull request and starts
`vibe --prompt-file ...` in a fresh empty directory containing only
that bundle (and the two prompt files). There is no repository around
the session, no project configuration, no session history: the bundle
is the entire context,
and isolation is enforced by construction, not by prompt discipline.
Programmatic mode denies any tool call that would need an approval, so
the reviewer answers from the bundle alone.

Each per-commit bundle (this document, the ADRs, the pull request
goal, the commit's message, its diff) is built deterministically by
the review driver. The reviewer answers with a **JSON report**
(`findings` with `file`, `line`, `rule`, `evidence`). The
driver script recomputes all counts locally and fails closed: an
invalid answer is a protocol failure. Exit codes drive the merge:

- `0` - zero findings (the merge driver may proceed),
- `1` - at least one finding (the developer iterates),
- `2` - protocol failure: session could not start or failed, invalid
  answer (fail-closed, never fail-open - never mergeable),
- `3` - preconditions unmet: the review never started (the head was
  not pushed, or CI had not concluded on it); not a verdict, not an
  attempt.

The walk closes with the **composition pass**: after the last
per-commit session, the driver builds one more bundle - the same
corpus, the pull request goal, the commit walk with every per-commit
finding, and the whole base-to-head diff - and runs one final
isolated session over it. That session judges what one-commit
isolation cannot: the goal at the head state, one commit undoing
another, the pull-request-level checklist items, and which
per-commit findings the head dissolves. The driver resolves every
supersession fail-closed (an unresolvable reference is a warning; the
finding stands), recomputes the standing counts locally, and gates on
them; the posted comment carries one block per commit plus the
composition pass.

The reviewer re-reviews after fixes until the walk is clean: the work
budgets are gone (owner directive of 2026-12-09, chat, issue #183) -
no attempt count, no cycle cap, convergence. In the
incremental mode (ADR-0021) the fix is judged where the finding
lives: the faulted commit is amended and its descendants
rebased - an additive fix commit leaves the slot faulted, and the walk
stops at the same commit again. `REVIEWER_MODEL` selects the reviewing
session's model - point it at a **different model family** than the
developer agent. To debug
locally, the per-commit bundles are kept under `.review/` - exactly
what each reviewer session saw.
