### Changed

- A pull request records its change as a file under `changes/`, not as lines in `CHANGELOG.md`.
  The release pull request folds every file into the release's section with
  `python scripts/changelog_fragments.py fold <version>`, so pull requests waiting to merge no
  longer conflict over `CHANGELOG.md`. A new `Changelog` check fails a pull request that changes
  `flux_engine/` or the source of `flux-stats` or `flux-engine-agentic` without a fragment, unless
  it carries the `skip-changelog` label, and refuses new lines under `## Unreleased`.
  `CHANGELOG.md` stays the release record, in the same form as before, and what it holds under
  `## Unreleased` is folded first at the next release.
