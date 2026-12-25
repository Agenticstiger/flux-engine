# Contributing

Thanks for helping build the FLUX Simulation Engine. Bug reports, fixes,
tests and documentation are all welcome. This page takes you from a fresh
clone to a pull request.

## Quick start

You need Python 3.11 or newer, [uv](https://docs.astral.sh/uv/), git and GNU
Make (on Windows, use WSL). Fork the repository on GitHub, then:

```bash
git clone https://github.com/<you>/flux-engine
cd flux-engine
git remote add upstream https://github.com/Agenticstiger/flux-engine
uv sync --extra dev && make test-fast
```

Maintainers with write access can clone the repository directly and skip the
fork; read `origin` wherever this page says `upstream`.

`make test-fast` runs every test except the ones marked `slow`. It takes
about a minute on a 16-core workstation and a few minutes on a laptop.
`uv run pytest` runs the whole suite, slow tests included, and takes tens of
minutes, so leave that to CI unless you are chasing a slow-test failure. Among
the slow tests are those that start Kafka and other services in Docker when it is
running; `-m "not slow"` leaves them out, for one folder too.

The FLUX specification repository is optional. Only the tests that read its
example bundles need it: clone it next to this repository
(`git clone https://github.com/Agenticstiger/flux ../FLUX`) to run them. Without
it they are skipped locally. CI and `make ci-local` refuse to skip them. CI reads
FLUX at the commit named in `.github/actions/checkout-flux/action.yml`; check that
commit out when a golden value here differs from CI's.

Those tests validate the examples with the `flux_spec` package from the same
checkout, as CI does, because an example can need a newer specification than
the released one (the towers example pins FLUID 0.7.6). Install it over the
released package with `uv pip install --no-deps ../FLUX`.

## Two distributions in one repository

This repository releases two distributions, from one tag and at one version
([ADR 0009](docs/adr/0009-flux-stats-distribution.md)):

- `flux-sim-engine`, the engine (`flux_engine/`, at the root), on Python
  3.11 or newer;
- `flux-stats` (`packages/flux-stats/`, import `flux_stats`), on Python 3.10
  or newer: the statistic
  registry, the record reader, the profile document reader, the fixed-point
  grid and the `FLX-nnnn` catalog. A profiler installs it where the data lives, without the
  engine, so it imports the standard library and nothing else, and
  `make imports` refuses an import of the engine from it.

They are one uv workspace, so the quick start's `uv sync --extra dev`
installs both. With pip, name the
member first: `pip install -e packages/flux-stats -e ".[dev]"`. The engine's
test run collects `packages/flux-stats/tests` too, and `make test-stats-alone`
runs those tests where no engine is installed, as CI's `flux-stats alone` job
does.

## Before you open a pull request

```bash
make check
```

That runs the static checks (ruff, black, mypy, import-linter, the
vocabulary lint, the naming guardrail, the licence-header check, the
skills drift check and the proof-material guard) and the fast tests. CI runs more:
the slow shards, and a matrix of operating systems and Python versions.
`make ci-local` mirrors all of it and takes about half an hour. It also runs
the lineage, publishing and Kafka sink tests against the real libraries, so
install those extras first: `uv sync --extra dev --extra lineage --extra
publish --extra kafka --group publish-test`.

CI on a pull request installs the versions that `uv.lock` records
(`scripts/ci_install.sh`), so a new release of a dependency changes nothing
until a pull request moves the lock. If you change a dependency in
`pyproject.toml`, run `uv lock` in the same pull request, and `uv lock` in
`e2e/roundtrip` too when the engine or `flux-stats` depends on it. To move one pin, run
`uv lock --upgrade-package <name>`. Dependabot moves the direct dependencies
weekly, and any pin that has a security advisory. The
scheduled runs install the newest releases that the ranges allow, so a release
that breaks something shows there and not on your pull request.

The tests that start Kafka brokers and a schema registry in Docker are not
part of `make ci-local`. CI runs a few of them on every pull request
(`make kafka-smoke`), and the `Kafka integration` workflow runs all of them
daily and on demand. Where Docker is running, `make kafka-integration`,
`make kafka-failures` and `make kafka-clones` run them too.

Two benchmarks run by hand and on no CI. `make bench` runs
`tests/bench/test_kafka_sink_overhead.py` and the other sink benchmarks; it
needs pytest-benchmark (`uv sync --extra dev --group accuracy`) and, for the
Kafka sink, the `kafka` extra. `python -m tests.bench.kafka_real_broker` times
the Kafka sink against a real broker and registry and needs Docker.

If you change a page under `docs/`, run the documentation checks too:

```bash
make docs-tools
make docs-lint
```

`make docs-tools` installs Vale, lychee and markdownlint-cli2 at the versions the repository
pins into `.tools/` and `tools/docs/node_modules/` (it needs Node 22 or later, and `make docs-lint`
needs [uv](https://docs.astral.sh/uv/) for the citation check). `make docs-lint` then runs the `Docs`
workflow's checks on your files, with the same configuration:

- `make docs-prose` is Vale, with the rules of `.vale/styles/Flux`: no em or en dashes, FLUX and FLUID
  in capitals, no Latin abbreviations (write "for example"), and a warning for hedging words. It also
  warns when a page reads above Flesch-Kincaid grade 10. That holds the pages a newcomer reads first, the
  tutorials, the how-to pages and the explanations; `.vale.ini` names them. Shorter sentences and plainer
  words bring a page down;
- `make docs-markdown` is markdownlint-cli2, as `.markdownlint-cli2.yaml` sets it;
- `make docs-links` is lychee, offline: every link that stays in the repository, and its anchor;
- `make citation-check` holds `CITATION.cff` to the version and date of the release it names and to
  the Citation File Format schema;
- `make docs-guards` runs each of those on pages in `tools/docs/selftest` that it must refuse and one
  it must accept. For the reading grade it shows that the warning appears on a hard page at a path of each kind
  `.vale.ini` names, and not at a path of each kind it leaves out.

`make docs-check` also holds every `fluxsim` command to the pages. Each command is run by a `console` or
`bash` block of a tested page, or it is listed in `NO_EXAMPLE_YET` in `tests/docs/cli_coverage.py` with
the reason no page runs it yet. The list only gets shorter. A pull request that adds a command adds a
block that runs it. When no page can run it, the pull request adds the list entry, raises
`COMMANDS_WITHOUT_AN_EXAMPLE` in `tests/docs/test_cli_coverage.py` by one, and says why in its
description. A pull request that makes a page run a listed command deletes the entry and lowers the
count. `python -m tests.docs.cli_coverage --list` shows where each command runs.

The `Docs` workflow also checks the links to other sites each week (`make docs-links-external`).

No CI job runs [the end-to-end harness](e2e/aws/README.md) under `e2e/aws/`.
It is a uv project of its own that checks FLUX the way a data owner would use
it, against a relational source on AWS, and is run by hand. Its privacy judge
measures the method on a TPC-DS-shaped dataset that holds no real people, and
is not a privacy guarantee.

A second harness, [`e2e/roundtrip`](e2e/roundtrip/README.md), needs no cloud. It
generates a truth, profiles it with `fluid profile` of a released forge-cli, writes
a bundle back from the profile with `fluxsim init`, runs it, and judges the copy
against the truth. It is a uv project of its own too. The `Round trip` workflow runs
it on pull requests that touch the engine, `flux-stats` or the harness, and weekly
with the newest forge-cli. `history.jsonl` keeps the scores of runs recorded by hand.

## Record the change

A pull request that changes `flux_engine/`, or the source of `packages/flux-stats` or
`packages/flux-engine-agentic`, adds a changelog fragment: one file under `changes/`, named after
the branch, that holds the lines the release will say. `changes/README.md` shows the format. Do not
edit `CHANGELOG.md`: the release pull request folds every fragment into it, so two pull requests
never conflict over its lines. The `Changelog` check fails a pull request that has no fragment, and
one that adds lines under `## Unreleased`. Label the pull request `skip-changelog` when nothing a
user sees changes, such as a refactor, a comment or a test.

## What a good change looks like

- **Tests with the code.** New behaviour comes with a test. A fix comes with
  a test that failed before it.
- **Determinism is the product.** The kernel packages (`core`, `world`,
  `runtime`, `expr`, `expr2`, `seam`) and `flux_stats` may not read the wall clock,
  draw random numbers or use process identity; the seed tree supplies every draw, and
  `make imports` enforces the rule. If a change moves a pinned digest under
  `tests/golden/`, that is a deliberate "golden move": regenerate the files
  and add a row to `GOLDEN-CHANGELOG.md` in the same commit. A test checks
  for the row.
- **Types and style.** ruff, black (line length 100) and mypy (every
  function in `flux_engine/` and `flux_stats/` annotated) run in CI.
- **Vendored code stays vendored.** `tools/product_guardrail/` is synced
  from a shared source; only `profile.py` is written by hand. The
  specification is the flux-spec package: change it in its own
  [repository](https://github.com/Agenticstiger/flux), not here.
- **Wording.** CI runs a vocabulary lint over the README, the docs, command
  help text and docstrings. When it flags a word, its message names the file
  and line. Reword and push again.
- **Pages a reader can find their way through.** A tutorial, how-to or
  explanation page ends with a `## Read next` section of links. A page of more
  than 600 lines opens, within its first 40 lines, with a blockquote that
  starts `**In short.**` and runs to at most five lines. A new term goes in
  `docs/reference/glossary.md`, in alphabetical order, as a definition of at
  most 40 words and a `See` line that links the page that explains it.
  `tests/docs/test_navigation.py` holds the shape of all three.
- **A new command comes with an example that runs.** Every `fluxsim` command is run by a `console` or
  `bash` block of a page that `tests/docs` tests, or is listed in `tests/docs/cli_coverage.py` with the
  reason it has none yet. Add the block to the page that fits the command. If no page can run it, add
  the list entry, raise the count in `tests/docs/test_cli_coverage.py` by one, and say why in the pull
  request. `tests/docs/test_cli_coverage.py` holds it.
- **No proof-system backends here.** The engine ships the `ProofSystem` port
  and `NoProofSystem`, the no-op that fills it. Real proof-system backends are
  out of scope for this repository and live in a separate commercial plugin,
  so the maintainers can't take a pull request that adds one, however good it is.
  `make proof-guard` (part of `make check`, and one of the jobs the required
  `CI gate` waits for) fails on the backend material it recognises, so you
  find out before a reviewer has to say it.

## Sign your commits (DCO)

The project uses the [Developer Certificate of Origin](https://developercertificate.org/)
instead of a CLA. If you contribute from outside the organisation that
maintains this project, sign off every commit:

```bash
git commit -s -m "fix: describe the change"
```

That adds a `Signed-off-by: Your Name <you@example.com>` line. The name and
email must match the commit's author. The check on your pull request fails
when a commit has no matching sign-off. If you edit in GitHub's web editor,
add the line yourself as the last line of the commit message. To repair a
branch:

```bash
git fetch upstream
git rebase --signoff upstream/main
git push --force-with-lease
```

Pull requests opened by the organisation's owners and members skip the check.
Their work is covered by the organisation's own ownership, so a sign-off adds
nothing. A member whose pull request is still checked should ask a maintainer to
add their login to `.github/workflows/dco.yml`.

## Commits and pull requests

- Start the pull request title and each commit title with a Conventional
  Commits type (`feat:`, `fix:`, `docs:`, `chore:`), like the existing history.
- Keep a pull request to one logical change.
- The maintainers merge pull requests by rebase, so every commit of a pull request lands on `main` as it is. Make each commit one task: one change, one Conventional Commits title, and its own sign-off (`git commit -s`). Fix a mistake in the commit it belongs to rather than adding a commit that mends it.
- CI must be green. The required check is `CI gate`.

## Licensing

By signing off you confirm that you have the right to submit the work under
the project's licence, which is in `LICENSE`.

Every file also states its licence and copyright holder, in the format of the
[REUSE](https://reuse.software/spec/) specification, and `make reuse` (part of
`make check`) fails on a file that does not. A new Python file, script or
workflow starts with this header, which `reuse annotate` writes:

```text
# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
```

You keep the copyright in what you write, so in a file you create, name
yourself or your employer on the copyright line. The licence line stays as it
is:

```bash
.venv/bin/reuse annotate --license Apache-2.0 --copyright "Your Name" \
  --year 2026 --copyright-prefix string path/to/new_file.py
```

Files that cannot take a header, or must not, are listed in `REUSE.toml`
instead: Markdown, JSON, `uv.lock`, and the data
whose bytes feed a digest (`tests/fixtures`, `tests/golden` and
`flux_engine/starter`). A header inside one of those would move a pinned digest
or show on a rendered page. Add a path of that kind to `REUSE.toml`.

## Bugs and security problems

Open an issue for bugs and ideas; the templates ask for what the maintainers need. If you
think you found a security problem, do not open an issue: follow
[SECURITY.md](SECURITY.md).

## Code of conduct

This project follows the [Contributor Covenant 3.0](CODE_OF_CONDUCT.md).
