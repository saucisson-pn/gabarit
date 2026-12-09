# saucisson-gabarit

The protocol drivers of the [gabarit](https://github.com/saucisson-pn/gabarit)
project template for AI-agent-driven development, one package behind one
CLI (ADR-0018).

The template ships a working protocol: two agents (developer and
reviewer) work autonomously inside a bounded blast radius (`daily`), and
a human decides at the day boundary (`main`). This package carries the
drivers of that protocol: in an instance, every make target of the day
maps to one `gabarit` subcommand.

## Installation

Requires Python >= 3.15.

```console
pip install saucisson-gabarit
```

An instance normally consumes the package as a uv workspace dependency,
the same way the template's own development environment does; a plain
install is enough to try the command.

## The command

`gabarit` is the only invocation surface, one subcommand per make
target:

| Subcommand      | Purpose                                                          |
| --------------- | ---------------------------------------------------------------- |
| `review`        | Run the per-commit review of a pull request                       |
| `review-commit` | Post one commit's review as its birth verdict (ADR-0026)          |
| `merge-pr`      | Merge a reviewed pull request into `daily` (fast-forward push)    |
| `probe-merge`   | Replay a branch onto `daily` and probe each commit green         |
| `pipeline`      | Run one pull request from green head to landed (ADR-0025)        |
| `sync-main`     | Prove the daily-to-main range and post the record                |
| `protection`    | Verify the GitHub merge settings and branch protections          |
| `loop`          | Run the unattended loop                                           |
| `loop-pool`     | Run one loop agent across the sibling instances                  |
| `english-only`  | Fail on French artifacts over the repository                     |
| `adr-sequence`  | Fail on a broken ADR series                                       |
| `audit-cards`   | List the card-less changes since the morning restore point        |
| `labels`        | Create the protocol labels on GitHub when missing                |
| `license-gate`  | Fail on a dependency license the allowlist rejects (N2)          |

Most subcommands need the repository context of an instance (its docs,
gates and GitHub access): they drive an instance, they are not useful
outside one.

## License

MIT.
