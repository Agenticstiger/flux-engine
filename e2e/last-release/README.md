# The last release against main

A contract and a profile that work with one release should work with the next. The tests check only what each of them
expects, so they can stay green when that breaks. This harness takes the inputs of the `init` tests, about a thousand, gives each
to the last release and to this checkout, and compares what they make of it.

It is a separate uv project, like [`e2e/roundtrip`](../roundtrip/README.md): not part of the repository's workspace, and in no
wheel. Its environment holds the released engine from PyPI, pinned by the hashes in `uv.lock`, on the NumPy of this checkout. The
[Last release](../../.github/workflows/last-release.yml) workflow runs it daily.

## What a run does

1. **Inputs.** The tests that call `init`, themselves or through a helper, run with a pytest plugin that saves each distinct
   contract, profile and set of options, and stops the test there. A new test adds its input by itself. An overlay is left out
   and counted, since the tests hold it as an object. Of one test function at most 40 inputs are
   taken, and the others are counted. One test's input is left out by name (`TOO_LARGE` in `cli.py`), since its run would draw a hundred million rows. Not taken either: a test's second `init` where it needs what the first one
   wrote, and a command a test starts as a process of its own. A test file that cannot be collected, an input that cannot be
   saved, far fewer inputs than there were, or fewer than half of them right with the release fail the run.
2. **Both engines.** Each input goes through `fluxsim init`, `run` and `verify`, once with each engine, each in its own environment.
3. **The release's run.** This checkout's `verify` reads the runs the release made: what a user meets who upgrades and verifies
   again.
4. **Comparison.** The run fails for each of these:
   - `release-run`: `verify` fails a line of a run the release made, and the release's own `verify` did not. An input that failed
     before is looked at too, line by line;
   - `digest`: the two wrote the same bundle, and the plan or the run has another digest;
   - `init`, `run`, `verify`: an input was right with the release, and this step fails now.

   A command that does not end in time (two minutes for the release, six for this checkout) fails nothing, since it can be the
   machine. The result names it, and compares what both had made until then. With more than one input in ten unended the
   run fails, since too little was compared.

   Where this checkout wrote another bundle or drew other rows, a failing `run` or `verify` can be chance. Such an input runs again
   with two other seeds, and is chance when both engines are right with one of them. A seed with which the release is not right
   says nothing. When no seed says anything and one of them did not end in time, the input is named and fails nothing. The first
   two kinds compare the same bytes, so they count at once.

## Run it

```console
uv sync --locked --extra dev --extra lineage
uv sync --locked --project e2e/last-release
cd e2e/last-release
.venv/bin/python -m flux_last_release run --work-root /tmp/last-release
```

`--only tests/author/test_x.py` takes the inputs of one test file. `--summary FILE` appends the result as Markdown. `--newest` asks PyPI
whether the pin is still the last release, and the result says so when it is not. The work folder keeps every bundle and run,
about 2 GB for all inputs.

All inputs take most of an hour. The workflow cuts them into shares, and so can you:

```console
.venv/bin/python -m flux_last_release save --work-root /tmp/inputs
.venv/bin/python -m flux_last_release compare --cases /tmp/inputs/cases --share 1/2 --work-root /tmp/first
.venv/bin/python -m flux_last_release compare --cases /tmp/inputs/cases --share 2/2 --work-root /tmp/second
.venv/bin/python -m flux_last_release result --shares 2 /tmp/first/share.json /tmp/second/share.json
```

`compare` judges nothing. `result` says red or green once, for all shares, and a share with no result is red.

## A difference that is wanted

Name it in `changed_on_purpose.toml`: a part of its text, copied from the result, the change note that tells a user so, and one
sentence why. The result then counts it as changed on purpose. An entry whose change note does not exist is refused, and one that
no input shows any more fails the run, so the list does not grow old. While an input did not end in time, such an entry is only named. When a release folds the change notes, an entry names
`CHANGELOG.md#<version>` instead, until the pin moves.

## Around a release

- **Before the tag,** the workflow runs on the release branch ([RELEASING](../../docs/RELEASING.md), step 3). The first line of its
  result names the commit it ran on, so a green daily run on the release's code counts as well.
- **In the release pull request,** the fold of the change notes deletes the files that `changed_on_purpose.toml` names. Point its
  entries at `CHANGELOG.md#X.Y.Z`.
- **Once the new version is on PyPI,** move the pin, in a pull request of its own: the version in `pyproject.toml`,
  `uv lock --project e2e/last-release`, and an empty `changed_on_purpose.toml`. It cannot be part of the release pull request,
  because the lock holds the hashes of the published files. Until then the result says at its top that the pin is old.
