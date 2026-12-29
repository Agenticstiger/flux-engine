# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

# The local mirror of CI.
#
# Every CHECK in .github/workflows/ci.yml is invoked as one of the targets
# below. That is what keeps this file honest: a check CI has and
# `make ci-local` does not cannot be added without adding a target here.
# Each target names the CI job it mirrors.
#
# The workflow does run a handful of commands that are not `make` targets,
# and none of them is a check. Counted from the workflow at the time of
# writing, they are: the installs (`scripts/ci_install.sh`), three assertions
# that the sibling FLUX checkout is on disk (a contributor does not need it,
# see below), one step printing the runner's cpu_count, the upload and the
# download of the coverage shards' data files, and the `CI gate` job's own
# aggregation of its dependencies' results. Setup and plumbing, in other
# words, not verdicts about the tree.
#
# Job names in .github/workflows/ci.yml:
#   Gates                     lint, format-check, typecheck, imports,
#                             register-lint, guardrail, skills-check, reuse, describe,
#                             gate-conform
#   Test (os, py, suite, shard)
#                             test-fast-shard (six shards per cell) or
#                             test-fast-cov-shard (the coverage cell, whose
#                             shard count is COVERAGE_SHARDS) on every shard; typecheck, test-vectors, test-digests,
#                             test-slow, describe and gate-conform on shard 1
#                             only, once per cell. test-fast and
#                             test-fast-cov are the unsharded form of the same
#                             selection, for a local run
#   Fast partition            fast-partition, memo-partition
#   Coverage (combined)       coverage-combine
#   Slow suite (shard)        slow-partition, test-slow-acceptance,
#                             test-slow-rest-shard (SLOW_SHARDS shards)
#   Packaging (wheel smoke)   packaging-smoke
#   flux-stats alone          test-stats-alone
#   flux-engine-agentic       test-agentic
#   Proof material            proof-guard
#   Memo keys (FLUX_CHECK_MEMOS, shard)
#                             test-memo-check-shard (MEMO_SHARDS shards);
#                             test-memo-check is the unsharded form, for a
#                             local run
#   Published flux_spec       test-published-spec; not in ci-local, which reads ../FLUX
#                             as it is and already runs these tests
#   CI gate                   aggregate only, no target of its own

.PHONY: ci-local lint format-check typecheck imports register-lint guardrail skills-check reuse proof-guard test-sandbox \
        test test-fast test-fast-cov test-fast-shard test-fast-cov-shard coverage-combine fast-partition \
        fast-durations test-vectors test-digests test-memo-check test-memo-check-shard memo-partition test-determinism \
        test-slow test-slow-acceptance test-slow-rest test-slow-rest-shard slow-durations slow-partition \
        describe gate-conform packaging-smoke test-stats-alone test-agentic lineage-extra publish-extra kafka-extra kafka-integration kafka-failures kafka-clones kafka-smoke test-published-spec \
        third-party-licenses release-guard first-run docs-gen docs-check docs-test help-snapshots check bench \
        docs-tools docs-prose docs-markdown docs-links docs-links-external citation-check docs-guards docs-lint

# Local runs use the repository virtualenv. CI installs into the runner's own
# interpreter and sets BIN= (empty) in the workflow env, so every tool below
# resolves on PATH there. GNU Make's ?= leaves an environment-defined variable
# alone even when its value is empty; verified on GNU Make 3.81, the macOS
# default. If that override ever failed to apply, the recipe would invoke a
# .venv path that does not exist on a runner and the step would fail loudly
# rather than skip quietly.
BIN ?= .venv/bin/

SHELL := /bin/bash
# Deliberately NOT `.SHELLFLAGS := -eu -o pipefail -c`: GNU Make 3.81 has no
# SHELLFLAGS variable at all, so a recipe that leans on it for pipefail
# silently gets none and a failing command on the left of a pipe is masked.
# Probed on this machine: `make -p` returns zero matches for SHELLFLAGS, and a
# recipe reading `false | cat` under that line still exits 0.
#
# Every recipe below is written without a load-bearing pipe instead. Each
# command is its own recipe line, and make stops on the first non-zero exit.

# The offline guard. Every pytest run CI makes in the main environment runs with
# sockets blocked, except to this machine: a test, or code under test, that tries
# to reach another host fails with SocketBlockedError, so "FLUX needs no network to
# produce results" is checked on every change (docs/explanation/offline.md).
#   --disable-socket     no socket may be created ...
#   --allow-hosts        ... except one that connects to loopback (the plugin then
#                        guards connect() rather than socket creation)
#   --allow-unix-socket  Unix domain sockets, which asyncio and xdist use
# A test that truly needs the network carries @pytest.mark.enable_socket, which a
# reviewer reads as a claim to check; none does today. The flags cover the test
# process only; the "Offline journey" CI job runs the CLI in a network namespace
# with no interface, which covers subprocesses too. `make test-fast OFFLINE=` runs
# without the guard when debugging a test that is not about the network.
OFFLINE ?= --disable-socket --allow-hosts=127.0.0.1,::1,localhost --allow-unix-socket

PARALLEL ?= -n auto --dist loadscope

# A separate, narrower width for the selections that carry the slow marker.
# Those tests spawn `fluxsim` as a real subprocess and materialise 25,000-subject
# worlds, so each one is already using a core of its own; running sixteen of
# them at `-n auto` on a sixteen-core machine double-books every core. Measured
# here: a whole-suite run at `-n auto` took 38m43s and killed a `fluxsim run`
# subprocess on its 600-second timeout (SIGKILL, returncode -9), while the same
# slow selections at this width were measured at 140s and 113s. `-n 2` is the
# width the shard timings in pyproject.toml were taken at, so it is the one the
# numbers describe.
PARALLEL_SLOW ?= -n 2 --dist loadscope
COVERAGE_FLOOR := 70
COVERAGE := --cov=flux_engine --cov=flux_stats --cov-report=term-missing --cov-fail-under=$(COVERAGE_FLOOR)

# The fast subset in SHARDS groups, for CI (pytest-split), or in COVERAGE_SHARDS
# groups on the coverage cell. SHARD is the group an invocation runs, 1 to
# SHARDS (1 to COVERAGE_SHARDS for the coverage target).
#
# The groups are balanced by the per-test durations in DURATIONS_FILE, which
# are relative weights, not CI timings. SPLIT_ALGORITHM is least_duration: each
# test goes to the group with the least work so far, so the groups come out
# within a few percent of each other. The default, duration_based_chunks, cuts
# the collection into contiguous runs, which keeps a whole module in one group
# and leaves the heaviest modules to set the length of the slowest shard.
# least_duration scatters a module across groups, so a module's own fixtures are
# built once per group that holds one of its tests; the shard timings in the
# pull request that chose it say what that costs.
#
# A stale file still gives an exact partition, only a less balanced one, and a
# test missing from it is weighted as the average of the others. `make
# fast-durations` rewrites the committed file. CI restores a fresher one that a
# push to main saved, and puts it at DURATIONS_FILE for the shards and the
# partition guard alike, so they split with the same numbers.
SHARDS ?= 6
COVERAGE_SHARDS ?= 6
SHARD ?= 1
SPLIT_ALGORITHM ?= least_duration
DURATIONS_FILE ?= tests/fast-durations.json
SPLIT = --splits $(SHARDS) --group $(SHARD) --splitting-algorithm $(SPLIT_ALGORITHM) --durations-path $(DURATIONS_FILE)
SPLIT_COV = --splits $(COVERAGE_SHARDS) --group $(SHARD) --splitting-algorithm $(SPLIT_ALGORITHM) --durations-path $(DURATIONS_FILE)

# Set by CI on a push to main, on the shards that time the suite for the next
# run, to `--store-durations --clean-durations`: the shard then writes the
# durations of the tests it ran, and only those, to DURATIONS_FILE.
DURATIONS_STORE ?=

# The slow `rest` selection in SLOW_SHARDS groups, split the same way with its
# own committed durations.
SLOW_SHARDS ?= 2
SLOW_DURATIONS_FILE ?= tests/slow-durations.json
SLOW_SPLIT = --splits $(SLOW_SHARDS) --group $(SHARD) --splitting-algorithm $(SPLIT_ALGORITHM) --durations-path $(SLOW_DURATIONS_FILE)

# One coverage data file per shard. A shard measures coverage but enforces no
# floor, because it ran a fraction of the tests and would fail any floor. The
# floor is enforced once, on the union, by `coverage-combine`.
COVERAGE_SHARD_FILE = .coverage.shard-$(SHARD)
COVERAGE_SHARD := --cov=flux_engine --cov=flux_stats --cov-report= --cov-fail-under=0
COVERAGE_SHARD_FILES = $(foreach n,$(shell seq 1 $(COVERAGE_SHARDS)),.coverage.shard-$(n))
CI_SCRATCH := build/ci

# The three selections that carry the slow marker between them. They are
# complementary by construction, not by an enumerated list, so a new slow test
# lands in exactly one of them with nothing to update here: anything under
# tests/acceptance goes to the acceptance shard, anything under tests/golden
# goes to the test cells, anything else goes to the rest shard. The
# `slow-partition` target checks that on every run.
DIGESTS := tests/golden tests/acceptance/test_one_byte.py

# Runs on the digests cell alongside DIGESTS, and deliberately NOT part of it.
# The closed-set rule turns a stray file in a bundle directory into a refusal,
# and macOS is the platform that writes .DS_Store, so the macOS cell has to run
# these. They are not slow-marked, and DIGESTS is also one third of the
# slow-marker partition checked by `slow-partition`, so folding them into
# DIGESTS makes that check fail with them as extras.
DIGESTS_EXTRA := tests/stages/test_input_digest_closed_set.py
SLOW_ACCEPTANCE := -m slow tests/acceptance --ignore=tests/acceptance/test_one_byte.py
SLOW_REST := -m slow --ignore=tests/acceptance --ignore=tests/golden

# Exactly what CI runs, target for target, and nothing CI does not run. It
# used to include `test`, the whole suite fast and slow together in one
# invocation, which no CI job performs. That configuration is the one that
# oversubscribes: it failed here at 38m43s with three Hypothesis deadline
# misses and a `fluxsim run` subprocess killed on its timeout. A gate that fails
# on a configuration nothing ships is worse than no gate, so ci-local now runs
# the CI selections and `test` stays available for a developer who wants it.
ci-local: lineage-extra publish-extra kafka-extra test-memo-check lint format-check typecheck imports register-lint guardrail skills-check reuse \
          proof-guard describe gate-conform slow-partition fast-partition memo-partition test-fast-cov test-digests \
          test-slow-acceptance test-slow-rest packaging-smoke test-stats-alone test-agentic

# The sibling ../FLUX checkout is optional: only the tests that read its example
# bundles need it, and without it they are skipped. A missing one must still
# fail the local mirror the same way it fails CI, where this is set at workflow
# level, so a green ci-local never has those tests skipped. A bare `make test`
# stays permissive for a developer who has not cloned the specification
# repository.
# Target-specific exports propagate to prerequisites, and running a
# prerequisite on its own does not see them; both verified on GNU Make 3.81.
ci-local: export FLUX_EXAMPLES_REQUIRED := 1

# The gate a contributor runs before opening a pull request: every static
# check, then the fast tests. CONTRIBUTING.md names it. Not a CI job of its
# own, and not a new check: it only composes targets that already exist, so
# the slow shards and the digest cells stay with `ci-local` and CI.
check: lint format-check typecheck imports register-lint guardrail skills-check reuse proof-guard test-fast

# ---------------------------------------------------------------- Gates
# Mirrors the `Gates` job. ruff, black and import-linter run there once for
# the whole pipeline: their verdicts are fixed by configuration rather than by
# the running interpreter (ruff and black pin target-version, and the import
# graph carries no interpreter branching).

# packages/flux-stats is the second distribution (ADR 0009): its source and its
# tests go through every static gate the engine's do.
STATS_DIR := packages/flux-stats

# packages/flux-engine-agentic is the third (the model-assisted mode, off by default and loaded
# by the core only when a command that needs it runs): not a uv workspace member, and not in
# the engine's test paths. Its source goes through ruff, black and mypy, and its tests through
# the first two, like flux-stats's; `make test-agentic` runs them.
AGENTIC_DIR := packages/flux-engine-agentic

lint:
	$(BIN)ruff check flux_engine tests scripts $(STATS_DIR) $(AGENTIC_DIR)

format-check:
	$(BIN)black --check flux_engine tests scripts $(STATS_DIR) $(AGENTIC_DIR)

# Mirrors `Gates`, and is repeated on every `full` cell of the `Test` matrix.
# This is the one linter not consolidated away: mypy pins python_version for
# the language level, but third-party stub resolution still follows the
# running interpreter and numpy is range-pinned.
# scripts/ is type-checked too, not just the package. Three of the four files
# there ARE gates (register_lint.py, release_guard.py, third_party_licenses.py),
# so the code deciding whether a release or a merge may proceed was the code no
# type gate covered. Adding it surfaced one real annotation error on the day it
# was switched on.
typecheck:
	$(BIN)mypy flux_engine $(STATS_DIR)/src/flux_stats $(AGENTIC_DIR)/src/flux_engine_agentic scripts

imports:
	$(BIN)lint-imports

# Mirrors `Gates`. Absorbs the whole former `register-lint` job.
register-lint:
	$(BIN)python scripts/register_lint.py

# Mirrors `Gates`. The positive side of the same discipline: register_lint.py
# bans a fixed vocabulary, this checks the names in use are the canonical ones.
# --self-test runs first, and on its own recipe line, because a corrupt
# registry must fail loudly rather than quietly bless the tree.
#
# CI ran this before `make ci-local` did. Adding it here closes that gap.
guardrail:
	$(BIN)python tools/product_guardrail/check.py --self-test
	$(BIN)python tools/product_guardrail/check.py

# Mirrors the `Gates` job. Holds every command, option, FLX code, link and
# declaration an agent skill under skills/ names to the engine as it is, so a
# change to the command line or a page a skill cites fails in the pull request
# that makes it (ADR 0033).
skills-check:
	$(BIN)python scripts/check_skills.py

# Every file states its licence and copyright holder: a header in each source
# file, and REUSE.toml for the files that cannot take one (see CONTRIBUTING.md).
reuse:
	$(BIN)reuse lint

# Mirrors the `Proof material` job. The engine ships the ProofSystem port and the
# no-op NoProofSystem; proof-system backends are out of scope for this repository
# (CONTRIBUTING.md), and this fails on anything that looks like one. It reads the
# files git knows, so a .venv or a build directory is never looked at.
proof-guard:
	$(BIN)python scripts/check_proof_material.py

# ------------------------------------------------------------- Releasing
# Deliberately NOT part of `ci-local`, which mirrors ci.yml's job list
# exactly and must keep doing so. The controls reach the pull-request path
# through tests/release/test_release_guard.py, which the fast subset
# collects like any other test; this target is for a releaser who wants the
# refusal on their own machine rather than on a pushed tag.
#
# Same shape as `guardrail` above, and for the same reason: --self-test on
# its own recipe line, first, so a guard that has stopped firing fails
# loudly rather than quietly blessing a release.
#
# This does NOT check the kernel version (flux_engine/core/kernels.py), and
# must not start. A kernelVersion is normative kernel behaviour hashed into
# inputDigest, not the package version, and `make test-digests` is a far
# stronger guard over it.
release-guard:
	$(BIN)python scripts/release_guard.py --self-test
	$(BIN)python scripts/release_guard.py --check-tree

# ----------------------------------------------------------------- Test
# Mirrors the `Test (os, python, suite)` matrix.

# Mirrors a `full` cell. Every cell but one runs this uncovered form.
test-fast:
	$(BIN)pytest $(OFFLINE) -m "not slow" $(PARALLEL)

# Mirrors the single ubuntu 3.14 `full` cell, the only one carrying the
# coverage floor. Coverage is a property of the source rather than of the
# interpreter, and measuring it roughly doubles the run. Note that
# [tool.coverage.report] fail_under = 70 enforces the same floor even without
# the flag; the flag is kept so the number is visible where it is enforced.
test-fast-cov:
	$(BIN)pytest $(OFFLINE) -m "not slow" $(PARALLEL) $(COVERAGE)

# Mirrors a `full` cell's `pytest, fast subset` step: group SHARD of SHARDS.
# The coverage cell's step is test-fast-cov-shard, group SHARD of COVERAGE_SHARDS.
# The coverage core (COVERAGE_CORE=sysmon, CI sets it) is chosen by the workflow.
#     make test-fast-shard SHARD=2
test-fast-shard:
	$(BIN)pytest $(OFFLINE) -m "not slow" $(PARALLEL) $(SPLIT) $(DURATIONS_STORE)

# The same step on the coverage cell: one shard, its own data file, no floor.
# `coverage-combine` joins the files and enforces the floor.
test-fast-cov-shard:
	COVERAGE_FILE=$(COVERAGE_SHARD_FILE) $(BIN)pytest $(OFFLINE) -m "not slow" $(PARALLEL) $(SPLIT_COV) $(COVERAGE_SHARD)

# Mirrors the `Coverage (combined)` job: joins the shards' data files and
# enforces the floor on the union, with the branch measurement
# [tool.coverage.run] turns on. The shard files are named, so a shard whose
# file is missing makes `coverage combine` fail on that path instead of
# passing as a lower total.
coverage-combine:
	$(BIN)coverage combine --keep $(COVERAGE_SHARD_FILES)
	$(BIN)coverage report --show-missing --fail-under=$(COVERAGE_FLOOR)

# Rewrites the committed durations from one whole run of the fast subset,
# dropping the entries of tests that no longer exist. Not a CI gate. It names
# the committed path, not DURATIONS_FILE, so a copy CI put elsewhere is left alone.
fast-durations:
	$(BIN)pytest -m "not slow" $(PARALLEL) --store-durations --clean-durations --durations-path tests/fast-durations.json

# Mirrors the macOS `digests` cell. The `golden` marker and the tests/golden
# directory do NOT overlap: no test under tests/golden carries that marker, so
# the determinism cell needs both selections rather than one.
test-vectors:
	$(BIN)pytest $(OFFLINE) -m golden $(PARALLEL)

# The generator plugin sandbox on this machine: the hostile-plugin probes, the limits and the
# parity of the worker with the engine's own process. Its tests fail, not skip, where the engine
# should apply a sandbox and none works, so a runner that lost its sandbox is a red check.
test-sandbox:
	$(BIN)pytest $(OFFLINE) tests/generators/sandbox $(PARALLEL)

# Mirrors a step that runs on EVERY cell of every matrix shape. The pinned
# plan.json, run-digest.json, component digests, artifact-size baseline and
# one-byte differentials. These are deselected by `-m "not slow"`, so before
# this pipeline they only ever ran in one job on one operating system.
test-digests:
	$(BIN)pytest $(OFFLINE) $(DIGESTS) $(DIGESTS_EXTRA) $(PARALLEL_SLOW)

# The generation suites with FLUX_CHECK_MEMOS on (flux_engine/generator/memo_check.py): every
# value a memo hands back is built again and compared, so a memo key that leaves out an input
# its build reads fails here instead of serving one plan's value to another. The fast subset of
# the suites that generate rows, then the golden fixtures, which tests/conftest.py marks slow as
# a whole. `make ci-local` runs this target.
#
# CI runs the same two selections in MEMO_SHARDS jobs, `test-memo-check-shard`: the fast subset
# of the suites split by pytest-split as the fast shards are, with the same algorithm and the
# same durations file, and the golden fixtures on shard 1 only. The check builds every kept
# value again, so these suites run several times slower than in the fast shards, and in one job
# they were the longest job of the run. `memo-partition` checks that the groups together are
# exactly the fast subset of the suites, so a test the split leaves out fails there.
MEMO_CHECK_SUITES := tests/stages tests/generator tests/kernel2 tests/seam tests/concordance
MEMO_SHARDS ?= 3
MEMO_SPLIT = --splits $(MEMO_SHARDS) --group $(SHARD) --splitting-algorithm $(SPLIT_ALGORITHM) --durations-path $(DURATIONS_FILE)
test-memo-check:
	FLUX_CHECK_MEMOS=1 $(BIN)pytest $(OFFLINE) -m "not slow" $(MEMO_CHECK_SUITES) $(PARALLEL)
	FLUX_CHECK_MEMOS=1 $(BIN)pytest $(OFFLINE) tests/golden $(PARALLEL_SLOW)

# One shard of `test-memo-check`, for CI:
#     make test-memo-check-shard SHARD=2
test-memo-check-shard:
	FLUX_CHECK_MEMOS=1 $(BIN)pytest $(OFFLINE) -m "not slow" $(MEMO_CHECK_SUITES) $(PARALLEL) $(MEMO_SPLIT)
	if [ "$(SHARD)" = 1 ]; then FLUX_CHECK_MEMOS=1 $(BIN)pytest $(OFFLINE) tests/golden $(PARALLEL_SLOW); fi

test-determinism: test-vectors test-digests

# ------------------------------------------------------------ Slow suite
# Mirrors the `Slow suite (shard)` matrix, one target per shard.

test-slow-acceptance:
	$(BIN)pytest $(OFFLINE) $(SLOW_ACCEPTANCE) $(PARALLEL_SLOW)

test-slow-rest:
	$(BIN)pytest $(OFFLINE) $(SLOW_REST) $(PARALLEL_SLOW)

# One of the SLOW_SHARDS groups of the `rest` selection: group SHARD.
#     make test-slow-rest-shard SHARD=2
test-slow-rest-shard:
	$(BIN)pytest $(OFFLINE) $(SLOW_REST) $(PARALLEL_SLOW) $(SLOW_SPLIT)

# Rewrites the slow durations from one whole run of the `rest` selection.
# Not a CI gate.
slow-durations:
	$(BIN)pytest $(OFFLINE) $(SLOW_REST) $(PARALLEL_SLOW) --store-durations --clean-durations --durations-path tests/slow-durations.json

# Mirrors the `pytest, slow subset` step on the seven-cell release shape, where
# the slow suite runs whole rather than sharded.
test-slow:
	$(BIN)pytest $(OFFLINE) -m slow $(PARALLEL_SLOW)

# The whole suite in ONE invocation, fast and slow together. No CI job does
# that, and neither does ci-local: at `-n auto` this oversubscribes badly
# enough to fail on timing rather than on behaviour. Kept as a developer
# convenience, and if you run it, pass a narrower width:
#     make test PARALLEL='-n 4 --dist loadscope'
test:
	$(BIN)pytest $(OFFLINE) $(PARALLEL) $(COVERAGE)

# Mirrors the `Published flux_spec` job, which checks out ../FLUX at the released tag of
# the flux-spec floor and keeps flux-spec from PyPI.
test-published-spec:
	$(BIN)pytest $(OFFLINE) $(PARALLEL) tests/test_flux_examples_gate.py \
		tests/seam tests/evidence tests/stages/test_scenario_emit.py \
		tests/stages/test_ship_fidelity_bundle.py tests/acceptance/test_public_verify.py

# Mirrors the `Fast partition` job.
#
# The same check for the fast subset, which CI runs in SHARDS groups on most
# cells and in COVERAGE_SHARDS groups on the coverage cell: for each of those
# splits, the groups together must be the whole `-m "not slow"` collection,
# with no test in two groups and none in no group. Compares collected node-id
# lists, not exit codes, and every collection is its own command, so a pytest
# that fails to collect aborts make rather than feeding a short list into a
# comparison that would then pass. The whole collection and each group are
# collected by the same command line apart from --splits and --group, with the
# same algorithm and the same durations file the shards use.
fast-partition:
	@mkdir -p $(CI_SCRATCH)
	$(BIN)pytest -m "not slow" --collect-only -p no:cacheprovider > $(CI_SCRATCH)/fast-all.txt
	for w in $(sort $(SHARDS) $(COVERAGE_SHARDS)); do for n in $$(seq 1 $$w); do $(BIN)pytest -m "not slow" --splits $$w --group $$n --splitting-algorithm $(SPLIT_ALGORITHM) --durations-path $(DURATIONS_FILE) --collect-only -p no:cacheprovider > $(CI_SCRATCH)/fast-group-$$w-$$n.txt || exit 1; done; done
	$(BIN)python scripts/check_split_partition.py $(CI_SCRATCH) fast-all fast-group $(SHARDS) $(COVERAGE_SHARDS)

# Mirrors the `The memo-check shards partition the generation suites` step on the
# `Fast partition` job: the MEMO_SHARDS groups of `test-memo-check-shard` together are exactly
# the fast subset of MEMO_CHECK_SUITES that `test-memo-check` runs, with no test in two groups
# and none in no group, collected by the same command line apart from --splits and --group.
# The golden fixtures are not split: shard 1 runs them whole.
memo-partition:
	@mkdir -p $(CI_SCRATCH)
	FLUX_CHECK_MEMOS=1 $(BIN)pytest -m "not slow" $(MEMO_CHECK_SUITES) --collect-only -p no:cacheprovider > $(CI_SCRATCH)/memo-all.txt
	for n in $$(seq 1 $(MEMO_SHARDS)); do FLUX_CHECK_MEMOS=1 $(BIN)pytest -m "not slow" $(MEMO_CHECK_SUITES) --splits $(MEMO_SHARDS) --group $$n --splitting-algorithm $(SPLIT_ALGORITHM) --durations-path $(DURATIONS_FILE) --collect-only -p no:cacheprovider > $(CI_SCRATCH)/memo-group-$(MEMO_SHARDS)-$$n.txt || exit 1; done
	$(BIN)python scripts/check_split_partition.py $(CI_SCRATCH) memo-all memo-group $(MEMO_SHARDS)

# Mirrors the `Slow selections partition the slow marker` step on the
# `Slow suite (acceptance)` shard.
#
# Also checks the SLOW_SHARDS groups of the `rest` selection against the whole
# of it, as `fast-partition` does for the fast subset.
#
# Compares collected node-id SETS, not exit codes. Each collection is its own
# recipe line, so a pytest that fails to collect aborts make rather than
# feeding a short list into a comparison that would then pass.
slow-partition:
	@mkdir -p $(CI_SCRATCH)
	$(BIN)pytest -m slow --collect-only -p no:cacheprovider > $(CI_SCRATCH)/slow-all.txt
	$(BIN)pytest $(SLOW_ACCEPTANCE) --collect-only -p no:cacheprovider > $(CI_SCRATCH)/slow-acceptance.txt
	$(BIN)pytest $(SLOW_REST) --collect-only -p no:cacheprovider > $(CI_SCRATCH)/slow-rest.txt
	$(BIN)pytest $(DIGESTS) --collect-only -p no:cacheprovider > $(CI_SCRATCH)/slow-digests.txt
	for n in $$(seq 1 $(SLOW_SHARDS)); do $(BIN)pytest $(SLOW_REST) --splits $(SLOW_SHARDS) --group $$n --splitting-algorithm $(SPLIT_ALGORITHM) --durations-path $(SLOW_DURATIONS_FILE) --collect-only -p no:cacheprovider > $(CI_SCRATCH)/slow-rest-group-$(SLOW_SHARDS)-$$n.txt || exit 1; done
	$(BIN)python scripts/check_split_partition.py $(CI_SCRATCH) slow-rest slow-rest-group $(SLOW_SHARDS)
	$(BIN)python -c "import pathlib; ids=lambda n: {l.strip() for l in pathlib.Path('$(CI_SCRATCH)/'+n).read_text().splitlines() if '::' in l}; parts=[ids('slow-acceptance.txt'), ids('slow-rest.txt'), ids('slow-digests.txt')]; every=ids('slow-all.txt'); dupes=set().union(*[a & b for i, a in enumerate(parts) for b in parts[i+1:]]); assert not dupes, 'selected by more than one job: %s' % sorted(dupes); union=set().union(*parts); assert union == every, 'missing: %s / extra: %s' % (sorted(every - union), sorted(union - every)); print('slow marker partitioned exactly: %d tests across %d selections (%s)' % (len(every), len(parts), ', '.join(str(len(p)) for p in parts)))"

# ------------------------------------------------------- CLI wire claims
# Mirror steps in `Gates` and on every `Test` cell.

# Exit code AND content. This step used to gate on the exit code alone, so
# truncated or malformed output would have passed. The spec_source assertion
# closes a recorded incident where an undeclared backend had CI running the
# vendored flux_spec copy while a development machine ran the installed
# distribution, silently.
describe:
	@mkdir -p $(CI_SCRATCH)
	$(BIN)fluxsim describe --self --json > $(CI_SCRATCH)/describe.json
	@head -3 $(CI_SCRATCH)/describe.json
	$(BIN)python -c "import json; d=json.load(open('$(CI_SCRATCH)/describe.json')); a=d['artifacts']; assert d['ok'] is True and d['exitCode'] == 0, d; missing=[k for k in ('commands', 'capabilities', 'version', 'spec_version') if not a.get(k)]; assert not missing, 'describe --self dropped %s' % missing; assert a['spec_source'] == 'flux_spec', 'not running the declared flux_spec distribution: spec_source=%r' % a['spec_source']; print('describe ok:', a['version'], a['spec_version'], a['spec_source'])"

# The equality catches a vector that fails. The floor catches a vector set
# that silently shrank, which comparing the count to itself would pass. A
# floor rather than an equality means legitimately adding a vector needs no
# edit here.
gate-conform:
	@mkdir -p $(CI_SCRATCH)
	$(BIN)fluxsim gate conform > $(CI_SCRATCH)/conform.txt
	@cat $(CI_SCRATCH)/conform.txt
	$(BIN)python -c "import re; t=open('$(CI_SCRATCH)/conform.txt').read(); m=re.search(r'(\d+)/(\d+) RFC-04 conformance vectors passed', t); assert m, 'gate conform reported no vector count: %r' % t; p, q = int(m.group(1)), int(m.group(2)); assert q >= 34, 'the vector set shrank to %d; the floor is 34' % q; assert p == q, 'only %d of %d vectors passed' % (p, q); print('conformance vectors: %d/%d' % (p, q))"

# ------------------------------------------------------------ Packaging
# Mirrors the `Packaging (wheel smoke)` job.
#
# Every other job runs from an editable install, where the source tree is on
# the path and package data is whatever happens to be on disk. This builds both
# distributions, the engine and flux-stats, in their own isolated interpreter
# (so a developer's .venv is never mutated), and smoke-tests each wheel from a
# directory that is not the source tree, so a broken
# [tool.setuptools.package-data] fails here rather than in a user's
# environment.
#
# flux-stats first, alone: a clean environment that installs its wheel with
# --no-index, so with nothing from an index, holds no other distribution, has
# no flux_engine to import, and reads the example profile. Then the engine:
# its wheel installed next to the flux-stats wheel it pins, both CLI gates,
# and the last two recipe lines scaffold the starter project from the
# installed wheel and run it through verify and ship: a wheel that lacks the
# starter files installs fine and then fails on the first command anyone types.
#
# With PKG_LOCK_DIR unset (every local run, and the Packaging job) the build
# toolchain and the engine's dependencies come from the index. The Packaging job
# holds them to uv.lock with pip's constraints (scripts/ci_install.sh), except in
# its scheduled run and in a release's first smoke test, which take the newest.
# The release workflow sets PKG_LOCK_DIR to a directory holding
# build-tools.txt and runtime.txt. Then the toolchain is installed from the
# first with --require-hashes and the wheels are built without build isolation,
# so the backend is the one that was hashed, and the engine's dependencies are
# installed from the second, the uv.lock export, with --require-hashes and
# --no-deps. `pip check` then proves the locked set satisfies the wheel. No
# step of a locked run resolves a version.
PKG_LOCK_DIR ?=
ifeq ($(PKG_LOCK_DIR),)
PKG_TOOLS_INSTALL = pip install --quiet --upgrade pip build
PKG_BUILD_FLAGS =
PKG_RUNTIME_INSTALL = pip install --quiet $(CI_SCRATCH)/pkg/dist/*.whl
else
PKG_TOOLS_INSTALL = pip install --quiet --require-hashes -r $(PKG_LOCK_DIR)/build-tools.txt
PKG_BUILD_FLAGS = --no-isolation
PKG_RUNTIME_INSTALL = pip install --quiet --require-hashes --no-deps -r $(PKG_LOCK_DIR)/runtime.txt \
	&& $(CI_SCRATCH)/pkg/venv/bin/pip install --quiet --no-deps --no-index $(CI_SCRATCH)/pkg/dist/*.whl \
	&& $(CI_SCRATCH)/pkg/venv/bin/pip check
endif

packaging-smoke:
	rm -rf $(CI_SCRATCH)/pkg
	mkdir -p $(CI_SCRATCH)/pkg
	$(BIN)python -m venv $(CI_SCRATCH)/pkg/build-env
	$(CI_SCRATCH)/pkg/build-env/bin/$(PKG_TOOLS_INSTALL)
	$(CI_SCRATCH)/pkg/build-env/bin/python -m build $(PKG_BUILD_FLAGS) --outdir $(CI_SCRATCH)/pkg/dist .
	$(CI_SCRATCH)/pkg/build-env/bin/python -m build $(PKG_BUILD_FLAGS) --outdir $(CI_SCRATCH)/pkg/dist $(STATS_DIR)
	$(BIN)python -c "import glob, sys, tarfile, zipfile; found = [(f, n) for f in sorted(glob.glob(sys.argv[1] + '/*')) for n in ([m for m in zipfile.ZipFile(f).namelist()] if f.endswith('.whl') else [m.split('/', 1)[-1] for m in tarfile.open(f).getnames()] if f.endswith('.tar.gz') else []) if n.startswith(('skills/', '.claude-plugin/'))]; assert not found, 'agent skills in a distribution: %s' % found; print('no skills/ or .claude-plugin/ path in the built wheels and source archives')" $(CI_SCRATCH)/pkg/dist
	$(BIN)python -c "import email, glob, sys, zipfile; wheel = zipfile.ZipFile(glob.glob(sys.argv[1] + '/flux_sim_engine-*.whl')[0]); held = email.message_from_bytes(wheel.read(next(n for n in wheel.namelist() if n.endswith('.dist-info/METADATA')))); faker = sorted(r for r in held.get_all('Requires-Dist') if r.lower().startswith('faker')); assert len(faker) == 2 and all(' extra == ' in r for r in faker), 'Faker outside the [text] and [dev] extras: %s' % faker; print('the wheel asks for Faker only in an extra:', '; '.join(faker))" $(CI_SCRATCH)/pkg/dist
	$(BIN)python -m venv $(CI_SCRATCH)/pkg/stats-venv
	$(CI_SCRATCH)/pkg/stats-venv/bin/pip install --quiet --no-index $(CI_SCRATCH)/pkg/dist/flux_stats-*.whl
	cd $(CI_SCRATCH)/pkg && ./stats-venv/bin/python -I -c "import importlib.metadata as m, importlib.util as u, sys; from flux_stats.profile import load_profile_text; names = sorted({d.metadata['Name'] for d in m.distributions()} - {'pip', 'setuptools'}); assert names == ['flux-stats'], names; assert u.find_spec('flux_engine') is None, 'flux_engine is importable'; profile, _ = load_profile_text(open(sys.argv[1], encoding='utf-8').read()); print('installed flux-stats', m.version('flux-stats'), 'alone reads a profile of', sorted(profile.tables))" "$(CURDIR)/docs/spec/profile-example.json"
	$(BIN)python -m venv $(CI_SCRATCH)/pkg/venv
	$(CI_SCRATCH)/pkg/venv/bin/$(PKG_RUNTIME_INSTALL)
	cd $(CI_SCRATCH)/pkg && ./venv/bin/python -I -c "import importlib.util as u; assert u.find_spec('faker') is None, 'a plain install brought Faker'"
	cd $(CI_SCRATCH)/pkg && ./venv/bin/fluxsim gate conform
	cd $(CI_SCRATCH)/pkg && ./venv/bin/fluxsim describe --self --json > describe.json
	$(BIN)python -c "import json; a=json.load(open('$(CI_SCRATCH)/pkg/describe.json'))['artifacts']; assert a['spec_version'], a; print('installed wheel describes:', a['version'], a['spec_version'], a['spec_source'])"
	cd $(CI_SCRATCH)/pkg && ./venv/bin/python -I -c "from flux_engine.result_format import SCHEMA_STAGES, result_schema, schema_ids; schemas = {s: result_schema(s) for s in SCHEMA_STAGES}; assert sorted(schema_ids()) == sorted(schemas) and all(d['oneOf'] for d in schemas.values()); print('installed wheel ships the result schemas of', ', '.join(SCHEMA_STAGES))"
	cd $(CI_SCRATCH)/pkg && ./venv/bin/fluxsim init project
	cd $(CI_SCRATCH)/pkg/project && ../venv/bin/fluxsim run . --verify --ship -o out

# ------------------------------------------------------- flux-stats alone
# Mirrors the `flux-stats alone` job. flux-stats is released on its own, and a
# profiler installs it without the engine (ADR 0009), so its tests have to pass
# where no flux-sim-engine is installed. This builds its wheel in an isolated
# interpreter, installs that wheel and its `test` dependency group (pip 25.1
# or newer reads a group from a named pyproject.toml) into a clean
# environment, checks that flux_engine cannot be imported there, and runs
# packages/flux-stats/tests under that package's own pytest settings. The
# wheel is built in place, so a build/ left over from an earlier build is
# removed first: setuptools would otherwise reuse it, and a module deleted
# from src/ would still be in the wheel these tests run against.
test-stats-alone:
	rm -rf $(CI_SCRATCH)/stats-alone
	mkdir -p $(CI_SCRATCH)/stats-alone
	$(BIN)python -m venv $(CI_SCRATCH)/stats-alone/build-env
	$(CI_SCRATCH)/stats-alone/build-env/bin/pip install --quiet --upgrade pip build
	rm -rf $(STATS_DIR)/build $(STATS_DIR)/src/flux_stats.egg-info
	$(CI_SCRATCH)/stats-alone/build-env/bin/python -m build --wheel --outdir $(CI_SCRATCH)/stats-alone/dist $(STATS_DIR)
	$(BIN)python -m venv $(CI_SCRATCH)/stats-alone/venv
	$(CI_SCRATCH)/stats-alone/venv/bin/pip install --quiet --upgrade pip
	$(CI_SCRATCH)/stats-alone/venv/bin/pip install --quiet $(CI_SCRATCH)/stats-alone/dist/flux_stats-*.whl --group $(STATS_DIR)/pyproject.toml:test
	$(CI_SCRATCH)/stats-alone/venv/bin/python -I -c "import importlib.util as u; assert u.find_spec('flux_engine') is None, 'flux_engine is importable, so this is not an environment without the engine'; print('flux_engine is not installed here')"
	cd $(STATS_DIR) && "$(CURDIR)/$(CI_SCRATCH)/stats-alone/venv/bin/pytest" -p no:cacheprovider

# ----------------------------------------------------- flux-engine-agentic
# Mirrors the `flux-engine-agentic` job. The model-assisted distribution is loaded by the core
# only from where it was installed, so its tests run against installed wheels, never an
# editable tree: this builds the engine, flux-stats and flux-engine-agentic wheels in an
# isolated interpreter, installs all three non-editable into a clean environment, and runs
# the package's own tests from its directory, then the core tests that need the distribution
# installed (the refusal's origin checks, `fluxsim models` and `fluxsim offline-kit` end to end, and `fidelity: agentic` staying refused) from the repository
# root under FLUX_AGENTIC_INSTALLED=1, which turns their skip into a failure. That run is
# `python -m pytest`, because the suite's conftest imports the `tests` package from the current
# directory: the tests' own process then holds the engine's source tree, while every `fluxsim`
# they start, and the distribution they check, are the installed wheels. The wheels
# are named on the install line, so the 0.21 line of the engine and flux-stats that the
# package requires resolves from them and not from an index. The package goes in with its
# `model-signing` extra, the library that checks a model's signature bundle, and the package's
# tests run under FLUX_MODEL_SIGNING_REQUIRED=1, which turns a signature test's skip into a
# failure. The library is never added to the root uv.lock or .venv. As for flux-stats, a build/
# left over from an earlier build is removed first.
AGENTIC_SCRATCH := $(CI_SCRATCH)/agentic
test-agentic:
	rm -rf $(AGENTIC_SCRATCH)
	mkdir -p $(AGENTIC_SCRATCH)
	$(BIN)python -m venv $(AGENTIC_SCRATCH)/build-env
	$(AGENTIC_SCRATCH)/build-env/bin/pip install --quiet --upgrade pip build
	rm -rf $(AGENTIC_DIR)/build $(AGENTIC_DIR)/src/flux_engine_agentic.egg-info
	$(AGENTIC_SCRATCH)/build-env/bin/python -m build --wheel --outdir $(AGENTIC_SCRATCH)/dist .
	$(AGENTIC_SCRATCH)/build-env/bin/python -m build --wheel --outdir $(AGENTIC_SCRATCH)/dist $(STATS_DIR)
	$(AGENTIC_SCRATCH)/build-env/bin/python -m build --wheel --outdir $(AGENTIC_SCRATCH)/dist $(AGENTIC_DIR)
	$(BIN)python -m venv $(AGENTIC_SCRATCH)/venv
	$(AGENTIC_SCRATCH)/venv/bin/pip install --quiet --upgrade pip
	AGENTIC_WHEEL=$$(ls $(AGENTIC_SCRATCH)/dist/flux_engine_agentic-*.whl) && $(AGENTIC_SCRATCH)/venv/bin/pip install --quiet $(AGENTIC_SCRATCH)/dist/flux_sim_engine-*.whl $(AGENTIC_SCRATCH)/dist/flux_stats-*.whl "$$AGENTIC_WHEEL[model-signing]" --group $(AGENTIC_DIR)/pyproject.toml:test "hypothesis>=6.100" "pytest-timeout>=2.3"
	$(AGENTIC_SCRATCH)/venv/bin/python -I -c "import importlib.metadata as m, importlib.util as u, json; d = m.distribution('flux-engine-agentic'); editable = json.loads(d.read_text('direct_url.json') or '{}').get('dir_info', {}).get('editable'); assert not editable, 'an editable install'; origin = u.find_spec('flux_engine_agentic').origin; assert 'site-packages' in origin, origin; print('flux-engine-agentic', d.version, 'is installed, not editable, at', origin)"
	cd $(AGENTIC_DIR) && FLUX_MODEL_SIGNING_REQUIRED=1 "$(CURDIR)/$(AGENTIC_SCRATCH)/venv/bin/pytest" -p no:cacheprovider
	FLUX_AGENTIC_INSTALLED=1 $(AGENTIC_SCRATCH)/venv/bin/python -m pytest -p no:cacheprovider tests/api/test_agentic_loading.py tests/cli/test_models_command.py tests/cli/test_offline_kit_command.py tests/cli/test_agentic_fidelity_stays_refused.py tests/agentic

# ------------------------------------------------------------ Lineage extra
# Mirrors the `Lineage extra` job. Every other target runs without the
# OpenLineage client, so its real-client tests skip and mypy does not see the
# client's annotations. This one needs the `lineage` extra
# (`uv sync --extra dev --extra lineage`) and fails when the client cannot be
# imported, so a mirror run cannot pass by skipping those tests.
lineage-extra:
	$(BIN)python -c "import openlineage.client" || { echo "lineage-extra needs the lineage extra: uv sync --extra dev --extra lineage" >&2; exit 1; }
	$(BIN)mypy flux_engine scripts
	$(BIN)pytest $(OFFLINE) -m "not slow" tests/lineage tests/cli/test_human_surface.py

# ------------------------------------------------------------ Publish extra
# Mirrors the `Publish extra` job. Every other target runs without pyiceberg,
# deltalake and obstore, so the Iceberg, Delta and object-store sink tests
# skip. This one needs the `publish` extra plus SQLAlchemy, which pyiceberg's
# in-memory catalogue uses (`uv sync --extra dev --extra publish --group
# publish-test`), and fails when a library cannot
# be imported or when any of those tests skips, so a mirror run cannot pass by
# skipping them.
publish-extra:
	$(BIN)python -c "import pyarrow, pyiceberg, deltalake, obstore, sqlalchemy" || { echo "publish-extra needs the publish extra and sqlalchemy: uv sync --extra dev --extra publish --group publish-test" >&2; exit 1; }
	$(BIN)pytest $(OFFLINE) -m "not slow" -rs --junitxml=$(CI_SCRATCH)/publish-extra.xml tests/sinks/test_iceberg.py tests/sinks/test_delta.py tests/sinks/test_object_targets.py
	$(BIN)python -c "import sys, xml.etree.ElementTree as E; s = [c.get('name') for c in E.parse('$(CI_SCRATCH)/publish-extra.xml').iter('testcase') if c.find('skipped') is not None]; sys.exit('publish-extra: tests skipped: ' + ', '.join(s)) if s else print('publish-extra: no test skipped')"

# ------------------------------------------------------------ Kafka extra
# Mirrors the `Kafka extra` job. Every other target runs without
# confluent-kafka, so the Kafka sink's registry and producer tests skip and
# mypy does not see the library's annotations. This one needs the `kafka`
# extra (`uv sync --extra dev --extra kafka`), type-checks the sink against the
# library, runs the sink's tests, and fails when the library cannot be
# imported or when any of those tests skips, so a mirror run cannot pass by
# skipping them. The tests that start a broker in Docker are not among them.
KAFKA_EXTRA_TESTS = $(filter-out tests/sinks/test_kafka_integration.py,$(wildcard tests/sinks/test_kafka_*.py)) \
	tests/stages/test_deliver_privacy_grade.py
kafka-extra:
	$(BIN)python -c "import confluent_kafka.schema_registry.avro, confluent_kafka.schema_registry.json_schema" || { echo "kafka-extra needs the kafka extra: uv sync --extra dev --extra kafka" >&2; exit 1; }
	$(BIN)mypy flux_engine/sinks/kafka.py $(wildcard flux_engine/sinks/_kafka_*.py)
	$(BIN)pytest $(OFFLINE) -m "not slow" -rs --junitxml=$(CI_SCRATCH)/kafka-extra.xml $(KAFKA_EXTRA_TESTS)
	$(BIN)python -c "import sys, xml.etree.ElementTree as E; s = [c.get('name') for c in E.parse('$(CI_SCRATCH)/kafka-extra.xml').iter('testcase') if c.find('skipped') is not None]; sys.exit('kafka-extra: tests skipped: ' + ', '.join(s)) if s else print('kafka-extra: no test skipped')"

# ------------------------------------------------------ Kafka integration
# Mirrors the `Kafka integration` workflow, .github/workflows/kafka-integration.yml.
# The sink against a real Apache Kafka broker and a Karapace registry that the
# tests start in Docker, and a broker that wants a token or a client certificate
# (tests/sinks/test_kafka_auth_integration.py), and the clean-up after a run that was stopped
# (tests/sinks/test_kafka_leftovers.py). Not part of `make ci-local`: it
# needs Docker and the `kafka` extra. The suite skips itself when Docker is not running, so this
# fails when any test skips or when none ran, and a run without Docker cannot
# pass.
kafka-integration:
	@mkdir -p $(CI_SCRATCH)
	$(BIN)pytest $(OFFLINE) -m slow -rs tests/sinks/test_kafka_integration.py tests/sinks/test_kafka_auth_integration.py tests/sinks/test_kafka_leftovers.py --junitxml=$(CI_SCRATCH)/kafka-integration.xml
	$(BIN)python scripts/require_ran.py $(CI_SCRATCH)/kafka-integration.xml kafka-integration

# The sink when the cluster fails under it: a three-node cluster behind Toxiproxy, with a node
# killed, the network broken, and a TLS and SCRAM listener (tests/sinks/test_kafka_failures.py).
# It also needs Docker, and fails in the same way when a test skips.
kafka-failures:
	@mkdir -p $(CI_SCRATCH)
	$(BIN)pytest $(OFFLINE) -m slow -rs tests/sinks/test_kafka_failures.py --junitxml=$(CI_SCRATCH)/kafka-failures.xml
	$(BIN)python scripts/require_ran.py $(CI_SCRATCH)/kafka-failures.xml kafka-failures

# A living clone's Kafka target against a real broker, a hundred `kill -9` while it sends, a pause
# until the broker forgot it, and the broker `clone up --local` starts
# (tests/clone/test_kafka_target_live.py, test_kafka_crash.py and test_local_broker_live.py). It
# also needs Docker, and fails in the same way when a test skips.
kafka-clones:
	@mkdir -p $(CI_SCRATCH)
	$(BIN)pytest $(OFFLINE) -m slow -rs tests/clone/test_kafka_target_live.py tests/clone/test_kafka_crash.py tests/clone/test_local_broker_live.py --junitxml=$(CI_SCRATCH)/kafka-clones.xml
	$(BIN)python scripts/require_ran.py $(CI_SCRATCH)/kafka-clones.xml kafka-clones

# The part of both suites that CI's `Kafka smoke` job runs on every event: a delivery read back in
# order, a producer that dies and one that aborts leaving nothing, a node killed in the middle of a
# stream, and a delivery over TLS with SCRAM. The tests are named one by one, so a renamed test
# fails the target instead of dropping out of it. It needs Docker, and fails when a test skips.
KAFKA_SMOKE_TESTS = \
	tests/sinks/test_kafka_integration.py::test_a_delivery_reads_back_in_order_on_javas_partitions_with_event_time \
	tests/sinks/test_kafka_integration.py::test_a_dead_producer_and_an_aborted_one_leave_nothing_and_a_clean_delivery_leaves_each_record_once \
	'tests/sinks/test_kafka_failures.py::test_a_node_killed_in_the_middle_of_a_stream_leaves_each_record_once[1]' \
	tests/sinks/test_kafka_failures.py::test_a_delivery_over_tls_with_scram_reads_back_whole
kafka-smoke:
	@mkdir -p $(CI_SCRATCH)
	$(BIN)pytest $(OFFLINE) -m slow -rs --junitxml=$(CI_SCRATCH)/kafka-smoke.xml $(KAFKA_SMOKE_TESTS)
	$(BIN)python scripts/require_ran.py $(CI_SCRATCH)/kafka-smoke.xml kafka-smoke

# ------------------------------------------------------------ First run
# Mirrors the `First run` workflow, .github/workflows/first-run.yml. It is its
# own workflow and not part of `ci-local`: it needs `uv` on PATH, and what it
# produces is a number to watch rather than a verdict about the tree.
#
# Builds the wheel, then does what a newcomer is told to do, through `uvx`, from
# a directory that is not this checkout and with an empty uv cache:
# `fluxsim init demo`, then `fluxsim run . --verify --ship -o out`. Prints the
# time to first success and fails when it passes the five-minute budget.
first-run:
	$(BIN)python scripts/first_run.py

# ----------------------------------------------------------------- Docs
# The pages under docs/reference/cli and docs/reference/errors are generated and
# never written by hand: the commands from the argparse tree, one page per FLX
# code from the error catalog (scripts/gen_docs.py). `docs-check` fails when a
# page is missing, differs from what the code would generate, or is left over
# from a command or code that is gone. It is not a separate CI step:
# tests/docs/test_generated_docs.py runs the same check inside the suite, on
# every cell, which is what turns drift into a red run. It also holds each
# command to the pages: every `fluxsim` command is run by a console or bash
# block of a tested page, or is listed in tests/docs/cli_coverage.py with the
# reason it has none yet, and that list may only get shorter
# (tests/docs/test_cli_coverage.py holds it in the suite, as above).
# `python -m tests.docs.cli_coverage --list` shows where each command runs.
docs-gen:
	$(BIN)python scripts/gen_docs.py

docs-check:
	$(BIN)python scripts/gen_docs.py --check
	$(BIN)python -m tests.docs.cli_coverage

# The prose, structure, link and citation checks of the documentation, in the
# `Docs` workflow (.github/workflows/docs.yml) and here, as the same programs
# reading the same files: .vale.ini and .vale/styles/Flux for prose,
# .markdownlint-cli2.yaml for Markdown structure, lychee.toml for links, and
# scripts/check_citation.py with cffconvert for CITATION.cff. They are not part of
# `ci-local`, which mirrors ci.yml: they fetch their pinned tools once
# (scripts/docs_tools.sh, into .tools/), and a download that fails should show as
# a red check of its own and not hold up an unrelated merge.
DOCS_FILES := README.md CONTRIBUTING.md docs
VALE := .tools/bin/vale
LYCHEE := .tools/bin/lychee
MARKDOWNLINT := tools/docs/node_modules/.bin/markdownlint-cli2

# Installs Vale, lychee and markdownlint-cli2 at the versions the repository pins.
docs-tools:
	scripts/docs_tools.sh

# Prose: dashes, the names FLUX and FLUID, Latin abbreviations, hedging words, the
# reading grade of the pages a newcomer reads (.vale.ini names them), and Vale's
# own rules for repeated words. A finding at level error fails; a warning is shown.
docs-prose:
	$(VALE) $(DOCS_FILES)

# Markdown structure: headings, lists, fences and tables as VuePress and GitHub
# draw them. The rules turned off are named in .markdownlint-cli2.yaml, each with
# its reason.
docs-markdown:
	$(MARKDOWNLINT)

# Every link that stays in this repository, with its anchor. Offline, so it runs
# on every change and never waits on another site.
docs-links:
	$(LYCHEE) --offline --no-progress --config lychee.toml $(DOCS_FILES)

# Links to other sites, which move or vanish without a change here: run by the
# `Docs` workflow every week, not on a pull request.
docs-links-external:
	$(LYCHEE) --no-progress --config lychee.toml --cache --max-cache-age 1d $(DOCS_FILES)

# CITATION.cff names the release a reader can install, and is valid Citation File
# Format. cffconvert runs through uvx at its pinned version, and its own dependencies are
# resolved as of the date below, so a release of one of them made after that date is not
# picked up. Move the date when the pin moves.
citation-check:
	$(BIN)python scripts/check_citation.py
	uvx --python 3.12 --exclude-newer 2026-12-18 --from cffconvert==2.0.0 cffconvert --validate -i CITATION.cff

# Each check above fails once on purpose before it is trusted: tools/docs/selftest
# holds a file that every check must refuse and one that every check must accept.
docs-guards:
	PYTHON=$(BIN)python scripts/docs_guards.sh

docs-lint: docs-prose docs-markdown docs-links citation-check docs-guards

# Runs every Markdown page as a test (tests/docs, harness.py says what a block
# means): the commands run, the output is compared with the page, the files the
# page tells you to write are written. In CI the page runs sit in the slow shard
# (tests/conftest.py, SLOW_MODULES), so a pull request runs them once; this
# target is the quick way to run only the documentation while writing a page.
# The pages are independent, so they are spread over the workers (`load`) rather
# than kept in one module's worker (`loadscope`, the default above).
docs-test:
	$(BIN)pytest $(OFFLINE) tests/docs -n auto --dist load

# Rewrites tests/cli/help-snapshots/ after a deliberate change to the command
# surface: structure.json, and the rendered help of each Python the CI matrix
# runs, because argparse lays help out differently from one minor version to the
# next. `uv run --isolated --frozen` builds a throwaway environment for each
# from uv.lock as it stands, so the lock is never rewritten and the
# development virtualenv is left alone. tests/cli/test_help_snapshots.py
# compares against what this writes.
help-snapshots:
	uv run --isolated --frozen --python 3.11 python tests/cli/_generate_help_snapshots.py
	uv run --isolated --frozen --python 3.12 python tests/cli/_generate_help_snapshots.py
	uv run --isolated --frozen --python 3.13 python tests/cli/_generate_help_snapshots.py
	uv run --isolated --frozen --python 3.14 python tests/cli/_generate_help_snapshots.py

# ---------------------------------------------------------------- Other
# Not a CI gate. What the output sinks cost next to generating the rows they
# write (tests/bench): needs the accuracy group for pytest-benchmark
# (`uv sync --extra dev --group accuracy`). One process, because
# pytest-benchmark switches itself off under xdist. FLUX_BENCH_ROWS sets the
# stream length (default 20000 for the file sinks, 100000 for the Kafka sink).
bench:
	$(BIN)pytest tests/bench -m slow -p no:xdist -p no:cacheprovider --benchmark-only \
	  --benchmark-columns=min,mean,max,rounds --benchmark-sort=name

# Not a CI gate. Regenerates THIRD_PARTY_LICENSES.md on demand.
third-party-licenses:
	$(BIN)python scripts/third_party_licenses.py
