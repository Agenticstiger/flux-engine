# Releasing

A release is a `vX.Y.Z` tag on a commit contained in `main`, plus a GitHub
Release. The Release carries five assets. Four are the wheel and the sdist of
each of the two distributions that `make packaging-smoke` builds. The fifth
is a CycloneDX SBOM of the engine's wheel installed into a clean environment.

The repository releases two distributions from one tag
([ADR 0009](adr/0009-flux-stats-distribution.md)): `flux-sim-engine`, and
`flux-stats` (`packages/flux-stats`), which is versioned by its own format and
which the engine requires as a range. The workflow builds flux-stats's files at
the tag's version, so at a release the two are at one version.

A release also goes to PyPI, flux-stats first and then the engine. The
workflow's `publish-flux-stats` and `publish-flux-sim-engine` jobs upload them
through Trusted Publishing, so no API token is stored anywhere.
The jobs run only while the repository variable `PYPI_PUBLISH` is `true` (it
is), and each waits for its own approval of the `pypi` environment.
See "Publishing to PyPI" below.

## The three version strings that are NOT the package version

Read this part before you bump anything.

| Constant | Where | What it is |
|---|---|---|
| `DEFAULT_KERNEL`, `KERNELS` | `flux_engine/core/kernels.py` | The kernel a new plan takes, and every kernel this engine implements. A `kernelVersion` is the semver of normative kernel behaviour. **Hashed into `inputDigest`.** |
| `SEED_TREE_VERSION` | `flux_engine/core/seedtree.py` | The seed-tree derivation wire version. |
| `TRACE_VERSION` | `flux_engine/core/trace.py` | The trace wire version. |

None of the three moves as part of cutting a release. Moving `DEFAULT_KERNEL`
moves every pinned digest of a new plan in the repository, which is a deliberate
golden move recorded in `GOLDEN-CHANGELOG.md`, not a release step. A recorded
plan keeps its digests, because every stage runs the kernel it names. If you
move the default by habit while bumping the package version, `make test-digests`
goes red on every cell of the matrix and no release is built.

The package version is the set of strings below, and only that set.

## Procedure

1. **One pull request** that changes:
   - `pyproject.toml`, `[project] version`, to `X.Y.Z`.
   - `flux_engine/__init__.py`, the hard-coded literal in the
     `except PackageNotFoundError` branch, to the same `X.Y.Z`. These are two
     copies of one string and the guard refuses a tag if they disagree.
   - `packages/flux-stats/pyproject.toml`, `[project] version`, to the same
     `X.Y.Z`. The release workflow builds, attests and uploads flux-stats's
     files named by the tag, so at a tag flux-stats is at the tag's version, and
     the guard refuses a tag where it is not.
   - The engine's requirement on flux-stats, in `pyproject.toml`'s
     `[project] dependencies`, to a range of flux-stats's line that admits that
     version: `flux-stats>=X.Y,<X.Z`, for example `flux-stats>=0.10,<0.11` at
     0.10.0. flux-stats is versioned by its own format and the engine requires
     the line it was tested with, not one release
     ([ADR 0009](adr/0009-flux-stats-distribution.md), amended). The guard
     refuses a requirement that is not a plain range, one with no floor or no
     ceiling, and one that does not admit flux-stats's version, on a pull
     request and at a tag. It does not check that the floor is high enough:
     the floor is the first release that has what the engine imports
     ([ADR 0009](adr/0009-flux-stats-distribution.md), point 2), so a bump
     that moves only the ceiling passes the guard and can install a pair
     that cannot import. A pre-release tag needs the pre-release in the floor
     (`flux-stats>=X.Y.ZrcN,<X.Z`), because `>=X.Y` sorts above `X.Y.ZrcN`.
   - `uv.lock`: the `flux-sim-engine` and `flux-stats` entries record the two
     projects' own versions, and `uv lock --check` fails while either differs
     from its `pyproject.toml`.
   - `CHANGELOG.md` and `changes/`: run `python scripts/changelog_fragments.py fold X.Y.Z`
     (add `--draft` to read the section first, and `--date YYYY-MM-DD` to name a day other than
     today's). It moves what `## Unreleased` holds and every fragment under `changes/`, oldest first,
     into a `## X.Y.Z - YYYY-MM-DD` section, and deletes the fragments. Run it in a full clone, so
     the fragments come in the order they merged. If the release has an opening paragraph, write it
     under `## Unreleased` before the fold: the fold puts it first in the section. Read the section
     once. The fold deletes the notes that `e2e/last-release/changed_on_purpose.toml` names, so point its
     entries at `CHANGELOG.md#X.Y.Z`. This pull request needs no fragment and no `skip-changelog` label: the check passes a
     pull request that adds a release section to `CHANGELOG.md`. `scripts/release_guard.py` refuses
     a tag with no such section, and a fragment left in `changes/` at the tag ships its change
     without its notes.
   - `CITATION.cff`: `version` to `X.Y.Z`, and `date-released` to the date in
     that changelog heading. A test compares both.
   - `packages/flux-engine-agentic/`: `[project] version` in its `pyproject.toml` and the fallback literal in
     `src/flux_engine_agentic/__init__.py` to `X.Y.Z`, and its requirement on the engine to
     `flux-sim-engine>=X.Y,<X.Z`, the line being released. `make test-agentic` installs the built engine wheel
     with the package, so the CI gate fails while the requirement names the line before. The comment in the
     `Makefile` that names the engine's line moves with them.
   - `SECURITY.md`: the supported-versions table, to `X.Y.x` yes and every earlier line no.
   - `tests/result_format/released_keys.json`: when it does not hold the release's `--json` result format
     (`flux_engine.result_format.FORMAT_VERSION`), add that version with its keys. Running
     `python tests/result_format/test_format_version_keys.py` prints the entry. A key added after the release then
     fails the tests until the minor is raised (RESULT-SPEC.md section 2).
   - The two places the docs tests compare with the output of
     `fluxsim --version`: the console block in
     `docs/tutorial/first-evidence-pack.md` and its fixture in
     `tests/docs/test_harness.py`.
   - The agent skills' plugin: `version` in `skills/.claude-plugin/plugin.json`
     to `X.Y.Z`, and every documentation link under `skills/` from
     `blob/v<old>/` to `blob/vX.Y.Z/`. `make skills-check` holds both to
     `pyproject.toml`'s version and fails while either is stale.

   - The comparison page and the roadmap. Re-verify `docs/explanation/compared.md` against the
     release's changelog, then update its "checked on" date, its "As published on" date and the version it
     names for FLUX. Do the same for the roadmap section of `README.md`. The speed roadmap says what is still
     open, so check it against the release, and say when a release shipped no performance work.

   Two more places hold the version only as an example. Nothing fails when they
   go stale, so move them too, for the next reader: the placeholder in
   `.github/ISSUE_TEMPLATE/bug_report.yml`, and the version the release guard's
   self-test fixtures use (`scripts/release_guard.py` and
   `tests/release/test_release_guard.py`).
2. **Run the guard locally**: `make release-guard`. It runs its own self-test
   first. It then checks that the two literals agree with each other. It also
   checks that the engine's requirement on flux-stats is a plain range with a
   floor and a ceiling that admits flux-stats's version.
3. **Start the release-grade tests on the release branch, then merge to `main`** through the normal
   gate. Its required status checks are `CI gate`, `Changelog fragment` and
   `Prose, structure, links and citation`. Bring the branch up to date with `main` first: then its
   tree is the merge commit's tree, and what passes on the branch counts for the merge commit. Start
   these beside the pull request's own run, all at once:

   ```text
   gh workflow run ci.yml --ref <branch> -f full_matrix=true
   gh workflow run ci.yml --ref <branch> -f full_matrix=true -f newest=true
   gh workflow run accuracy-nightly.yml --ref <branch>
   gh workflow run last-release.yml --ref <branch>
   ```

   The first runs the whole suite on seven cells on the versions that `uv.lock` records, as the tag
   will. Without it, the seven cells run on those versions for the first time on the tag. The second
   does the same on the newest releases that the ranges allow, as the weekly run does, the third is
   the accuracy program's nightly tier, and the fourth gives every input of the `init` tests to the last release
   and to this one (`e2e/last-release/README.md` says what else a release changes there). A dispatched `CI` run includes the Kafka integration, which the
   weekly run leaves to a daily run of its own. The second can be left out when the last weekly `CI`
   run and the last daily Kafka run are green and ran on the release's code, and the third and
   the fourth when their last daily run is and did. A dispatched `CI` run waits for no other run. A new commit on
   the branch needs new runs: cancel the ones the old commit started.

   No required check waits for these runs, so the pull request can merge while one of them still runs
   or is red. Step 4 is where they count.

   If a host application runs a canary against each release, run it on the merge commit before you
   tag (see "The canary of a host application").
4. **Tag the merge commit and push the tag** (see "Tags and attestations"), once all of this holds:

   - every run of step 3 has finished, and is green;
   - they ran on the merge commit's tree. Compare it with the commit the runs name (`gh run view <id>
     --json headSha`):

     ```text
     git fetch origin main <the commit they ran on>
     git rev-parse '<the commit they ran on>^{tree}' '<the merge commit>^{tree}'
     ```

     When the two differ, because something else merged in between, push a temporary branch at the
     merge commit, start the runs on it, and delete it afterwards. `--ref main` would test
     whatever `main` holds by then.

   The merge queue has run `CI` on the merge commit itself, before it landed, so the tag need not wait
   for `main`'s own run of the same commit.

   ```text
   git tag -a --no-sign vX.Y.Z -m "flux-sim-engine and flux-stats X.Y.Z" <the merge commit>
   git push origin vX.Y.Z
   ```

   `.github/workflows/release.yml` takes it from there. It refuses a tag that
   disagrees with the tree and runs the whole suite on seven cells. It builds both
   distributions in a read-only job and attests them in a second job. It then checks
   that its own attestation refuses an altered wheel, and publishes the GitHub Release.
   The PyPI upload follows once a reviewer signs off on the `pypi` environment
   (see "Publishing to PyPI").

   The seven cells install the versions that `uv.lock` records. A person who installs
   the wheel gets the newest releases that the ranges allow, so on a tag the packaging
   job also installs the built wheel that way and smoke-tests it. The whole suite meets
   the newest releases only in step 3's second run and in the scheduled ones. The weekly `CI` run also
   checks the pin files under `.github/ci` against the OSV advisories. When it fails there,
   regenerate the file with the command in its `.in` file.

5. **After the tag, bump the site.** The docs site lives in the `Agenticstiger/flux` repository and
   carries the pages of the latest release tag. In that repository:
   - update `scripts/engine-docs.ref` to the new tag;
   - run `scripts/sync-engine-docs.sh`;
   - update the version lines of the guide in `docs/guide/from-your-data.md`;
   - add any engine page that is new in this release to the `/engine/` sidebar in `docs/.vuepress/config.ts`.

## How the release jobs are split

The workflow keeps the job that installs packages apart from the jobs that can
sign or publish.

| Job | Permissions | Installs packages |
|---|---|---|
| `guard` | `contents: read` | No. `scripts/release_guard.py` uses the standard library only. |
| `ci` | `contents: read` | The whole suite, as `ci.yml` runs it on any tag or pull request. |
| `build` | `contents: read` | Yes, from hashes only. It builds the four distributions, smoke-tests them, writes the SBOM and the release body, and uploads the artifacts `dist` and `release-extras`. |
| `release` | `contents: write`, `id-token: write`, `attestations: write` | No. It downloads the artifacts, checks them against the digests `build` recorded, attests the four files, verifies the attestation, and creates the GitHub Release. |
| `publish-flux-stats` | `id-token: write`, and the `pypi` environment | No. It downloads `dist`, checks the digests again, and uploads the flux-stats files. |
| `publish-flux-sim-engine` | `id-token: write`, and the `pypi` environment | No. It waits for `publish-flux-stats`, downloads `dist`, checks the digests again, and uploads the engine files. |

A package that was compromised at release time therefore runs in `build`, which
cannot write to the repository, mint a signing token or publish. The signing and
publishing jobs run pinned actions and the `gh` CLI, and execute nothing they
downloaded. `tests/test_release_workflow.py` holds that line.

## How the build is pinned

Every install in `build` is checked against hashes, so nothing is resolved on
the day of a release.

- The build toolchain (uv, the `build` frontend, setuptools and wheel) is in
  `.github/release/build-tools.txt`, and the SBOM tool is in
  `.github/release/sbom-tool.txt`. Both are installed with
  `pip install --require-hashes`. Each is generated from the `.in` file beside
  it; the command is in that file's header. Regenerate them when you want a newer
  toolchain, review the diff, and commit them like any other change.
- The engine's runtime dependencies come from `uv.lock`. The job exports them
  with `uv export --locked`, which fails if the lock is out of step with
  `pyproject.toml`, and installs the export with `--require-hashes --no-deps`.
  `pip check` then confirms the locked set satisfies the built wheel.
- `make packaging-smoke PKG_LOCK_DIR=<dir>` is the locked form of the target
  `ci.yml` runs. It builds both distributions without build isolation, so the
  hashed setuptools is the backend that runs. Without `PKG_LOCK_DIR` the target
  behaves as it always has.

## Tag shape

`vX.Y.Z`, with an optional `aN`, `bN` or `rcN` suffix, which publishes as a
GitHub pre-release. A `.devN` or `.postN` tag is refused, because tagging the
working version string is the obvious way around the version checks.

## Tags and attestations

Release tags are annotated and not signed. The maintainers decided this on
2026-11-22. A signature on a tag would only say that someone held a key, and
the people who consume a release need to know something else: which workflow
built the files they downloaded.

That is what the release's GitHub attestations prove. The release workflow
attests the build provenance of the four distribution files, and the
attestation names the workflow, the repository and the commit that produced
them. Check a downloaded file against it:

```text
gh attestation verify <file> --repo Agenticstiger/flux-engine
```

The workflow also confirms, before it publishes anything, that it can read its
own attestation and that it refuses an altered wheel. An annotated tag still
carries the tagger's name, the date and the message, so the tag is not
anonymous. It is only unsigned. Tag with `--no-sign`, so that a global `tag.gpgSign`
setting does not sign it, and never with `-s`.

The release workflow does not look at who made the tag. It checks that the tag
agrees with the tree and that its commit sits on `main`.

## Publishing to PyPI

The `publish-flux-stats` and `publish-flux-sim-engine` jobs use PyPI Trusted
Publishing, so no API token is stored anywhere. They run only while the
repository variable `PYPI_PUBLISH` is `true`. Each job waits for its own
approval of the `pypi` environment, so a release asks for two approvals,
flux-stats first. Trusted Publishing matches the repository, the workflow file
name and the environment name, not the job name, so the publishers on pypi.org
need no change for the split.

PyPI refuses a distribution whose dependencies contain a direct reference such
as `flux-spec @ git+https://...`, so every dependency stays a version range.

The setup below is done for this repository. `flux-stats` was registered on
2026-11-16 with a placeholder, 0.0.1, that holds no code and only keeps the
name. A pending publisher reserves nothing, and the engine's dependency on it
made the name worth taking before that dependency was published. Before the
first release that carries flux-stats, check its trusted publisher on the
project's own Publishing page on pypi.org. The publisher must name
`Agenticstiger`, `flux-engine`, `release.yml` and `pypi`. Without the
publisher, the first upload is refused and nothing reaches PyPI. A fork, or a
renamed project, repeats all of it, for each project:

1. On pypi.org, open your account's Publishing page and add a pending publisher
   on the GitHub Actions tab, once for each project:
   - PyPI project name: `flux-sim-engine`, and again `flux-stats`
   - Owner: `Agenticstiger`
   - Repository name: `flux-engine`
   - Workflow name: `release.yml`
   - Environment name: `pypi`

   One workflow and environment may publish several projects, but each project
   needs its own publisher entry. A pending publisher does not reserve the
   name, so register it before anyone else registers the project. It becomes an
   ordinary publisher on the first upload. To hold a name before the first
   release, upload a placeholder instead and add the publisher on the project's
   page. Use a version no release will use (0.0.1). The flux-stats upload step
   skips a file PyPI already holds, so a placeholder at the release version
   would stand in for the attested file.
2. On GitHub, create the environment `pypi` (Settings, Environments), add yourself
   as a required reviewer so every upload waits for a human, and under deployment
   branches and tags allow only the tag pattern `v*`.
3. On GitHub, add the repository variable `PYPI_PUBLISH` with the value `true`
   (Settings, Secrets and variables, Actions, Variables).
4. Before the first tag, add a ruleset (Settings, Rules) that limits who may
   create `v*` tags. The "release tags are immutable" ruleset blocks deletion and
   force-moves, not creation. A tag runs the workflow file of the commit it points
   at, so the `pypi` environment's reviewer, who gives the approval for each of the
   two publish jobs, and this ruleset are what stop an unreviewed tag from
   publishing.

The upload carries PEP 740 attestations; the pypa action turns them on by
default.

flux-stats is uploaded by its own job, before the engine, because the engine
requires it: an engine on PyPI with no flux-stats release inside its range
would install nowhere. The engine's job needs the flux-stats job and waits for
its own approval. A host application's canary may run between the two (see "The
canary of a host application").

The hold between the two approvals is bounded by the `dist` artifact's
retention, 7 days: the engine's job downloads `dist`, so approve or reject it
within 7 days of the build. On a red canary, reject the engine's job
and release a new patch version. flux-stats at the rejected version stays on
PyPI, and the engine of the next patch version requires a range that admits it.

The flux-stats job skips a file PyPI already holds, so a re-run of it does not
stop at files an earlier attempt uploaded. The engine's job does not skip: a
file of its name already on PyPI is not one this run attested, so the upload is
refused.

If the upload fails, the GitHub Release already exists, so running the whole
workflow again is refused by the guard. Fix the cause (the publisher
registration, the environment, a classifier or dependency PyPI refuses) and use
"Re-run failed jobs" on the run. That works for 7 days, the time the `dist`
artifact is kept.

### The canary of a host application

A host application may keep a canary: a job that installs the engine at a commit
and runs the host's own tests on it. When it runs depends on whether PyPI
already holds a flux-stats that the engine's new requirement admits.

- **PyPI holds one.** Run the canary once, as it is written, on the merge commit
  and before the tag.
- **PyPI holds none**, as when the release moves the requirement to a new line of
  flux-stats. pip cannot install the engine at that commit before the tag, so the
  canary runs twice:
  1. Before the tag, on the merge commit, with flux-stats from that same commit.
     Run the canary's own test steps, in the host's CI or on your machine in a
     container, and replace its install step by one command that names both:

     ```text
     pip install \
       "flux-stats @ git+https://github.com/Agenticstiger/flux-engine@<the merge commit>#subdirectory=packages/flux-stats" \
       "flux-sim-engine @ git+https://github.com/Agenticstiger/flux-engine@<the merge commit>"
     ```

  2. Between the two PyPI approvals, once flux-stats is on PyPI, on the tagged
     commit and exactly as it is written.

Tag only when the run before the tag is green. When there is a second run, approve
the engine's job only once that run is green too. The first run shows that the code
works with the host, and only the second shows that the published flux-stats does.
A canary that installs with uv needs `--no-sources` for that: without it, uv takes
flux-stats from the engine's commit and never reads PyPI for it.

## When the guard refuses a tag you already pushed

Nothing has been published at that point, so the fix is to move the tag:

```text
git push origin :refs/tags/vX.Y.Z
git tag -d vX.Y.Z
# fix the pull request, merge it, then tag again
```

That deletion works because a repository admin can bypass the tag ruleset,
and that is deliberate: a mistyped tag has to be removable.

Release tags are covered by a repository ruleset, "release tags are
immutable", which applies `deletion` and `non_fast_forward` to `refs/tags/v*`.
Read its limit honestly. An admin can bypass it, so it does not stop an admin.
It stops a workflow token, an automation, and an accidental force-push. When
an admin does move a tag, it puts a bypass on the record.
The workflow's ancestry check constrains what a tag may RELEASE; the ruleset
constrains what it may become afterwards, for everything that is not an admin.

## What a release does not claim

The wheel is built once, so it is not claimed to be byte-reproducible.
`build-system.requires` floats at `setuptools>=77.0.3` for a developer's own
build, while the release build runs the setuptools in
`.github/release/build-tools.txt`; a cross-time rebuild check would have to land
before any claim of reproducibility.

## The merge queue on `main`

Every pull request reaches `main` through the queue. The ruleset `main: CI gate` requires
three checks: `CI gate`, `Changelog fragment` and `Prose, structure, links and citation`.
A workflow behind one of them needs a `merge_group` trigger, or the queue waits for a check
that never reports.

The ruleset `main merge queue` squashes and merges a group only when every entry of it
passes the required checks. It builds up to 5 entries at once, merges up to 5 at a time,
needs only one entry to merge, and gives the checks 60 minutes.

`dco.yml` and `first-run.yml` run on pull requests and are not required checks, so they
have no `merge_group` trigger.

## The FLUX commit CI reads

Every job that checks FLUX out reads the commit that
`.github/actions/checkout-flux/action.yml` names, except two that check FLUX out
themselves: `Published flux_spec` reads the released tag, and the weekly `FLUX main`
workflow reads FLUX main. Moving the commit is a pull request that brings the new golden
values with it. The weekly run says beforehand what a move would change. It is not a
required check. Read its last run before a release: a red one says what the next move of
the commit has to bring, and why.
