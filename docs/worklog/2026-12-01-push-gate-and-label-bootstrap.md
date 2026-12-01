# The push gate and the protocol label bootstrap

- Date: 2026-12-01
- Type: feature (pull request #39; the template's revert/docs-only/hotfix
  taxonomy targets direct commits)
- Scope: .pre-commit-config.yaml, Makefile, README.md,
  scripts/labels.py, scripts/__main__.py, scripts/tests/test_labels.py
- Motive: the fix/10 session pushed a head with a failing lint because a
  pipe ate make's exit code (PR #11, repaired by fixup and force-push),
  and skipped its mandated escalation because the needs-human label
  does not exist; the template checks neither mechanically (issue #38,
  owner directive 2026-12-01).
- Evidence: py_compile pass on labels.py, __main__.py, test_labels.py
  and the daily _shared.py (Python 3.12.14); all 7 tests of
  scripts/tests/test_labels.py pass under a manual runner
  (monkeypatch shim, __future__ annotations patched into the local
  check copy only, nothing patched was pushed); make check not run
  (no make binary, no git, package installation blocked in the
  preparing sandbox), CI carries the full gate; the .pre-commit-config
  addition mirrors the existing english-subject local hook and was not
  machine-validated locally (no YAML parser in the sandbox).
- Known limits: the pre-push gate is local - a clone without make
  install has no hook and API-driven pushes never touch local hooks;
  CI and branch protections stay the remote gate. The labels fetch
  reads one page (100 labels). Makefile and __main__.py collide with
  open PRs #26 and #27; the later merge rebases.
- Alternative: the fast fronts (lint, typecheck, imports) at push time
  instead of the full make check; rejected - the honest gate is the
  one CI runs, and an instance narrows its own pre-commit
  configuration if the push-time cost hurts.
