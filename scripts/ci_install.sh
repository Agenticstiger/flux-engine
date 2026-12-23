#!/usr/bin/env bash
# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0
#
# How a CI job installs Python packages.
#
#   scripts/ci_install.sh project [--extra NAME]... [--group NAME]...
#       flux-stats and the engine, editable, into the interpreter on PATH.
#   scripts/ci_install.sh checkout DIR
#       The package in DIR over the release `project` installed. Its dependencies stay
#       as they are.
#   scripts/ci_install.sh constraints [--with FILE | --only FILE]
#       Hold every later install of the job to the versions in uv.lock. For jobs that
#       build wheels and install them into environments of their own. FILE pins what
#       uv.lock does not record (--with), or everything, where the job's Python is older
#       than uv.lock covers (--only). This holds versions, not hashes: pip checks the
#       hash of every file or of none, and a wheel built a minute ago has none.
#
# FLUX_DEPS=locked (the default): the versions uv.lock records, so a new release changes
#   nothing until a pull request moves the lock. `project` checks their hashes too.
# FLUX_DEPS=newest: the newest releases the ranges in pyproject.toml allow, as a
#   person's `pip install` gets them. The scheduled runs set it.
set -euo pipefail

fail() {
  echo "ci_install: $1" >&2
  exit 2
}

deps="${FLUX_DEPS:-locked}"
mode="${1:-}"
[[ "${deps}" == "locked" || "${deps}" == "newest" ]] ||
  fail "FLUX_DEPS is '${deps}', not 'locked' or 'newest'"
[[ "${mode}" == "project" || "${mode}" == "checkout" || "${mode}" == "constraints" ]] ||
  fail "say 'project', 'checkout' or 'constraints', not '${mode}'"
shift

cd "$(dirname "${BASH_SOURCE[0]}")/.."
# uv, setuptools, wheel and build, each with its hashes. The release job builds with
# the same file, so a pull request is checked with the toolchain a release uses.
toolchain=".github/release/build-tools.txt"
scratch="${RUNNER_TEMP:-$(mktemp -d)}/ci-install"
mkdir -p "${scratch}"

install_toolchain() {
  python -m pip install --quiet --require-hashes -r "${toolchain}"
}

lock_export() {
  # --locked fails when pyproject.toml asks for something uv.lock does not record.
  python -m uv export --quiet --locked --no-emit-workspace "$@"
}

project() {
  local extras=() groups=() selection=() suffix=""
  while [[ $# -gt 0 ]]; do
    [[ $# -ge 2 ]] || fail "'$1' needs a name"
    case "$1" in
      --extra) extras+=("$2") ;;
      --group) groups+=(--group "$2") ;;
      *) fail "unknown argument '$1'" ;;
    esac
    selection+=("$1" "$2")
    shift 2
  done

  if [[ "${deps}" == "newest" ]]; then
    if [[ ${#extras[@]} -gt 0 ]]; then
      suffix="[$(IFS=,; echo "${extras[*]}")]"
    fi
    python -m pip install --upgrade pip
    python -m pip install -e packages/flux-stats -e ".${suffix}" ${groups[@]+"${groups[@]}"}
    return
  fi
  install_toolchain
  lock_export ${selection[@]+"${selection[@]}"} -o "${scratch}/requirements.txt"
  python -m pip install --require-hashes --no-deps -r "${scratch}/requirements.txt"
  # No build isolation: an isolated build fetches the newest setuptools.
  python -m pip install --no-deps --no-build-isolation -e packages/flux-stats -e .
  # --no-deps above installs what the lock names; this fails if that is not enough.
  python -m pip check
}

checkout() {
  [[ $# -eq 1 ]] || fail "'checkout' takes one directory"
  if [[ "${deps}" == "newest" ]]; then
    python -m pip install --no-deps "$1"
  else
    # The setuptools `project` installed builds it, not the newest one.
    python -m pip install --no-deps --no-build-isolation "$1"
  fi
}

constraints() {
  local held="${scratch}/constraints.txt" lock="${scratch}/lock.txt" file pin
  [[ $# -eq 0 || ( $# -eq 2 && ( "$1" == "--with" || "$1" == "--only" ) ) ]] ||
    fail "'constraints' takes --with FILE, --only FILE or nothing"
  [[ $# -eq 0 || -f "$2" ]] || fail "there is no file '$2'"
  if [[ "${deps}" == "newest" ]]; then return; fi

  if [[ "${1:-}" == "--only" ]]; then
    # No toolchain here: its pins start at Python 3.11, as uv.lock does.
    cp "$2" "${held}"
  else
    install_toolchain
    lock_export --all-extras --all-groups --no-hashes -o "${lock}"
    cp "${lock}" "${held}"
    # What uv.lock does not record: the toolchain and FILE.
    for file in "${toolchain}" ${2:+"$2"}; do
      while read -r pin; do
        grep -qi "^${pin%%==*}==" "${lock}" || echo "${pin}" >> "${held}"
      done < <(sed -n 's/^\([A-Za-z0-9][A-Za-z0-9._-]*==[^\\]*\).*/\1/p' "${file}")
    done
  fi
  {
    echo "PIP_CONSTRAINT=${held}"
    echo "PIP_BUILD_CONSTRAINT=${held}"
    echo "UV_CONSTRAINT=${held}"
    echo "UV_BUILD_CONSTRAINT=${held}"
  } >> "${GITHUB_ENV:?ci_install: 'constraints' sets variables for the later steps of a job}"
}

"${mode}" "$@"
