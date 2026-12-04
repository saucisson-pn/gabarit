# Gabarit - project template for AI-agent-driven development

An opinionated, **language-agnostic** project template for
**AI-agent-driven development**: two agents (developer + reviewer)
work autonomously all day inside a bounded blast radius (`daily`), a
human decides at the day boundary (`main`).

The template ships the **protocol** (constitution, decisions, review
and merge drivers) and the **tools**, no product code: your coding
agent (Vibe Code or any other) creates the product code per instance,
in the language of your choice, under the same rules. All development
artifacts are in **English**: code, comments, documents, commit
messages. Alongside the protocol ships the **`notify` tool**
(`tools/notify/`): the contact channel of the agent protocol, and the
worked example of every rule.

## Quick start

```console
uv sync                 # exact environment from the committed lockfile
make check              # the full quality gate (the Python tools)
uv run gabarit --help   # the driver command: one subcommand per make target
uv run notify smoke    # prove the notification pipeline is alive
```

The **`gabarit` command** (the `saucisson-gabarit` package, ADR-0018) is
the only invocation surface of the drivers: `uv run gabarit
<subcommand>` - `review`, `merge-pr`, `probe-merge`, `night`, `day`,
... - with the make targets as thin sugar over it. A module path is
implementation, not interface; the documentation never cites one.

To receive Discord notifications:

```console
cp .env.example .env
# edit .env: DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
uv run notify send --severity question --message "Need a decision on X." --issue-identifier "PR-42"
```

## What is in the box

| Area              | Where                                                        |
| ------------------ | ------------------------------------------------------------ |
| Constitution      | `AGENTS.md` - the short contract every session re-reads      |
| Working protocol  | `docs/protocol.md` - day/night cycles, merge gates, escalation |
| Code rules        | `docs/rules.md` - architecture, style, review checklist, reviewer contract |
| Decisions         | `docs/decisions/` - the template's ADRs (0001-0099); project ADRs start at 0100 |
| Day audit         | `docs/worklog/` - one hand-written file per record          |
| Agent runtime     | `.vibe/` permissions profile - ADR-0006                      |
| Human contact     | the `notify` tool in `tools/notify/` - ADR-0006               |
| Drivers           | `tools/gabarit/` - the `saucisson-gabarit` package; one subcommand per make target - ADR-0001, ADR-0018 |
| Gates manifest    | `gates.yaml` + `docs/gates.md` - activation, catalog, formats - ADR-0012 |
| Root inventory    | `allowed-root.txt` - the tracked top-level whitelist - ADR-0012 |

## The repository layout

```text
AGENTS.md                the constitution (re-read every session)
docs/protocol.md         day cycle, branch model, developer and escalation contracts
docs/rules.md            architecture and style rules, review checklist, reviewer contract
docs/decisions/          the ADRs and their process
docs/worklog/            the human's audit trail (agents never read it)
tools/gabarit/            the drivers package: review, merge-pr, probe-merge, night, ... (ADR-0018)
tools/notify/            the notification tool (reference application)
tools/gates/             per-environment gate flavors (react ships first, ADR-0012)
gates.yaml               the gate activation manifest (ADR-0012)
allowed-root.txt         the tracked top-level whitelist (ADR-0012)
.vibe/                   the agent runtime profile and the night prompts
```

An instance's product code is created per instance, in the language's
conventional layout (for a Python instance: `src/`), under the same
architecture and style rules (ADR-0001).

## Setting up a repository from this template

1. Clone **inside the WSL/Linux filesystem** (`~/...`), never on
   `/mnt/c` (also an I/O question). On WSL, mount Windows drives
   read-only or not at all: `/etc/wsl.conf` → `[automount]`.
2. `uv sync` - the environment comes from the committed `uv.lock`
   (ADR-0001). To change it: `uv lock`, then commit the updated
   lockfile. The instance pins `saucisson-gabarit` in its committed
   lockfile (ADR-0018): the drivers are a dependency, never a copied
   directory - an instance never carries a copy of the drivers.
3. The drivers answer at `uv run gabarit <subcommand>` and at the
   make targets, which are thin sugar over that command (issue #78).
   Smoke path: `uv sync --locked`, `make check`, `uv run gabarit
   --help`.
3. At the first Vibe Code session, review `.vibe/config.toml` and
   **trust the folder** - the runtime permissions profile is then
   loaded (ADR-0006). Keep the CLI current before widening it.
4. Create the `daily` branch from `main`
   (`git branch daily && git push -u origin daily`), then enable
   branch protections per `docs/protocol.md` (`main` and `daily`,
   required `check` and `security` status checks, linear history,
   force pushes forbidden on both - `daily` is never rewritten
   (ADR-0005); no auto-merge, no reviewer check - ADR-0006).
5. `make labels` - create the protocol labels (`needs-human`,
   `blocked`, `night-claimed`): the protocol commands them and `gh`
   fails when they are missing (issue #38). Idempotent; existing
   labels stay untouched.
6. `make install` - the environment and every local gate hook:
   commit-time, commit-msg, and pre-push: every `git push` runs
   `make check` first and a red gate refuses the push (issue #38).
7. Dependabot is active through `.github/dependabot.yml`
   (ADR-0013): nothing to install, no account to create. There is no
   release machinery to enable on an instance (ADR-0018): a build is
   its commit SHA, and an external milestone is a plain git tag the
   human creates.
8. Replace `YOUR_GITHUB_USERNAME` in `.github/CODEOWNERS`.
9. Set `DISCORD_WEBHOOK_URL` in the CI/CD secrets or `.env`.
10. Install the Vibe CLI on the working machine and sign in
   (ADR-0006): `make review` runs the reviewer as a headless local
   session on the plan's included usage, no API key needed. Install
   the `gh` CLI and authenticate it (`gh auth login`): the merge,
   review and night drivers speak to GitHub through it, with no
   token of their own. `REVIEWER_MODEL` and `REVIEWER_MAX_TOKENS` in
   `.env` tune the session.

## Migrating an existing instance to the pinned package

The four existing derived repositories each carry a copied, drifting
`scripts/` directory. The migration is one issue per instance:

1. Remove the copied drivers from the instance.
2. Add the pinned dependency: `uv add saucisson-gabarit==X.Y.Z`, commit
   the lockfile change.
3. Run the protocol gates (`make check`, `make verify-protection`)
   and re-point the instance's automation at `uv run gabarit
   <subcommand>`.
4. From there Dependabot owns the bumps (ADR-0013): template fixes
   arrive as ordinary version bumps in the instance's queue.

## Releasing the drivers package

`saucisson-gabarit` is versioned semver in `tools/gabarit/pyproject.toml`
(breaking major, feature minor, fix patch - no dynamic version
machinery). A release is a human act: create a `vX.Y.Z` tag on the
commit to publish (`git tag vX.Y.Z && git push origin vX.Y.Z`); the
`publish` workflow then builds the wheel and the sdist and publishes
them to PyPI through trusted publishing (OIDC, no stored credential).
No branch or pull request can publish. Registering the trusted
publisher on pypi.org is a one-time human action outside this
repository.

## License

MIT - see `LICENSE`.
