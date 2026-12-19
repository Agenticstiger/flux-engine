#!/usr/bin/env bash

# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

# Install the documentation checkers at the versions this repository pins, into .tools/.
#
# `make docs-lint` and the Docs workflow (.github/workflows/docs.yml) run these copies, so a
# check on a laptop and in CI is the same program reading the same configuration
# (.vale.ini, .markdownlint-cli2.yaml, lychee.toml). Vale and lychee are release archives,
# each checked against the sha256 its project publishes, read when the pin was set; the
# Markdown checker is installed from tools/docs/package-lock.json, which npm checks by
# integrity. Run it again after a pin moves: a tool already at its version is kept.
#
# Usage:  scripts/docs_tools.sh
set -euo pipefail

VALE_VERSION=3.32.0
LYCHEE_VERSION=0.24.2

cd "$(dirname "$0")/.."
tools="$PWD/.tools"
mkdir -p "$tools/bin"

case "$(uname -s)/$(uname -m)" in
  Linux/x86_64)
    vale_asset="vale_${VALE_VERSION}_Linux_64-bit.tar.gz"
    vale_sha=2ef171fe912ba94b3d0c41460920140484704c78d5fcb21207b7279938124252
    lychee_asset=lychee-x86_64-unknown-linux-gnu.tar.gz
    lychee_sha=1f4e0ef7f6554a6ed33dd7ac144fb2e1bbed98598e7af973042fc5cd43951c9a
    ;;
  Linux/aarch64 | Linux/arm64)
    vale_asset="vale_${VALE_VERSION}_Linux_arm64.tar.gz"
    vale_sha=5c51964e2cdac552a960603a66f08a9bc117843761dbafc579aa701390bfe7f3
    lychee_asset=lychee-aarch64-unknown-linux-gnu.tar.gz
    lychee_sha=91a7bd65685da41b90ccb9bc867a3d649a7818042dae04ff405e55a25bddee4c
    ;;
  Darwin/arm64)
    vale_asset="vale_${VALE_VERSION}_macOS_arm64.tar.gz"
    vale_sha=890a9d03d22e3552f5086f456f6f9e87dd4d50ffb77619a113fe3410c32be260
    lychee_asset=lychee-aarch64-apple-darwin.tar.gz
    lychee_sha=c9d3740ea2d891854d37116c9fba840f37b6e7c89d330e7db84ac333631c4977
    ;;
  Darwin/x86_64)
    vale_asset="vale_${VALE_VERSION}_macOS_64-bit.tar.gz"
    vale_sha=5d4532d2b4c8afa52631c51b4609683a64f4eef6d5890db809cc0d3dc8d650f5
    lychee_asset=lychee-x86_64-apple-darwin.tar.gz
    lychee_sha=887503a9cff667d322b8d0892b40bf49976eb9507af8483220a3706cdad55978
    ;;
  *)
    echo "docs_tools: no pinned binaries for $(uname -s)/$(uname -m);" >&2
    echo "  install Vale ${VALE_VERSION} and lychee ${LYCHEE_VERSION} as .tools/bin/vale and .tools/bin/lychee" >&2
    exit 2
    ;;
esac

sha256() {
  if command -v sha256sum > /dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi
}

# Everything downloaded lands under one scratch directory, removed when the script ends
# for any reason: a refused archive, a failed download and a normal finish alike.
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# Fetch an archive, refuse it unless its sha256 is the pinned one, and copy out the one
# program it holds.
install_binary() {
  local name=$1 url=$2 sha=$3
  curl -fsSL --retry 3 -o "$work/$name.tar.gz" "$url"
  if [ "$(sha256 "$work/$name.tar.gz" | cut -d' ' -f1)" != "$sha" ]; then
    echo "docs_tools: REFUSED $url: its sha256 is not the pinned $sha" >&2
    exit 1
  fi
  mkdir "$work/$name-out"
  tar -xzf "$work/$name.tar.gz" -C "$work/$name-out"
  local found
  found="$(find "$work/$name-out" -type f -name "$name" | head -n 1)"
  if [ -z "$found" ]; then
    echo "docs_tools: $url holds no $name" >&2
    exit 1
  fi
  install -m 0755 "$found" "$tools/bin/$name"
}

if ! "$tools/bin/vale" --version 2> /dev/null | grep -q " ${VALE_VERSION}$"; then
  install_binary vale \
    "https://github.com/errata-ai/vale/releases/download/v${VALE_VERSION}/${vale_asset}" "$vale_sha"
fi
if ! "$tools/bin/lychee" --version 2> /dev/null | grep -q " ${LYCHEE_VERSION}$"; then
  install_binary lychee \
    "https://github.com/lycheeverse/lychee/releases/download/lychee-v${LYCHEE_VERSION}/${lychee_asset}" \
    "$lychee_sha"
fi

# The Markdown checker, exactly as tools/docs/package-lock.json names it and its dependencies.
# Its math parser, micromark-extension-math, asks for katex 0.16, and no 0.16 release holds the
# security update for katex. markdownlint-cli2 pins katex 0.18.2 for that parser in its own
# package.json, but npm reads overrides from the root project only, so tools/docs/package.json
# repeats the pin. The checker reads math with the parser and never draws it. Drop the override
# once the parser asks for a katex release that holds the update.
npm ci --prefix tools/docs --ignore-scripts --no-audit --no-fund --loglevel=error

echo "[docs_tools] $("$tools/bin/vale" --version), $("$tools/bin/lychee" --version)," \
  "markdownlint-cli2 $(node -p "require('./tools/docs/node_modules/markdownlint-cli2/package.json').version")"
