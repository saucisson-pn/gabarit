# PR #undefined - docs: open the pull request before the worklog card in the night flow

- Date: 2026-12-01
- Type: pull request
- Scope: .vibe/prompts/night-auto.md, .vibe/prompts/night-issue.md, docs/protocol.md, docs/rules.md
- Motive: the night prompts ordered the worklog card before the pull request number exists; the 2026-11-30 instance run paid for it (a pre-numbered card on feat/26, two card-placement review blocks, a forbidden force-push squash on PR #64). Issue #undefined.
- Evidence: four text edits prepared against the daily tarball (codeload, 341c067); make check not run in the preparing session (no make binary, no git, package installation blocked in the preparing sandbox); text-only change, English by construction; CI on the PR head runs the full gate.
- Known limits: a session dying between gh pr create and the card commit still leaves a card-less pull request; the recovery path covers it and the reviewer finding is now honest.
- Alternative: pre-computing the number (draft PR then rename, placeholder card) - rejected: every variant adds an exception state to document; the reorder has none.
