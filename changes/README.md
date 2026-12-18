# Changelog fragments

A pull request that changes what users see adds one file here, a changelog fragment.
The release pull request folds every fragment into `CHANGELOG.md` and deletes it, so
pull requests never edit the same lines of `CHANGELOG.md` and never conflict over it.

Name the file after your branch, with `-` for `/`: `changes/fix-report-paths.md` for the
branch `fix/report-paths`. A name holds letters, digits, `.`, `_` and `-`, starts with a
letter or a digit, and ends in `.md`. Write it as the lines will read in
`CHANGELOG.md`: one or more of these headings, each followed by its bullets.

- `### Added`
- `### Changed`
- `### Deprecated`
- `### Removed`
- `### Fixed`
- `### Security`
- `### Known issues`

For example:

```markdown
### Fixed

- `fluxsim clone gc PATH` finishes the removal a cut sweep left half done. The folder
  was read as a clone, or as nothing once its `clone.json` was gone.

### Known issues

- A power cut in the middle of a fork can leave a fork folder that fails its check.
```

Bullets sit one under another, and the release keeps them that way. A line of a bullet
that starts with `#`, such as a comment in a code block, is indented with the bullet, so
it never reads as a heading.

The `Changelog` check fails a pull request that changes `flux_engine/`, or the source of
`flux-stats` or `flux-engine-agentic`, and adds or updates no fragment. Label the pull
request `skip-changelog` when nothing a user sees changes, such as a refactor or a comment.
No pull request adds lines under `## Unreleased` in `CHANGELOG.md`: the check refuses them. The
release pull request, which adds a release section to `CHANGELOG.md`, needs no fragment.

To see what the next release will say, without changing anything:

```bash
python scripts/changelog_fragments.py fold 1.2.3 --draft
```

The release pull request runs the same command without `--draft` (see `docs/RELEASING.md`).
It moves what `## Unreleased` holds and every fragment, oldest first, into
`## 1.2.3 - <date>`. A paragraph `## Unreleased` holds before its first heading opens that
release, so the release pull request adds the release's opening paragraph there first.
