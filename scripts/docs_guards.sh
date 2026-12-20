#!/usr/bin/env bash

# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

# Each documentation check must fail on purpose before it is trusted. This runs every check
# over the files in tools/docs/selftest: a page of each kind it must refuse, and a page it
# must accept. A check that passes a bad page, or refuses the good one, fails here, so a
# rule that was loosened by accident, or a tool that stopped reading its configuration, is
# found by this and not by a page that slipped through.
#
# Usage:  scripts/docs_guards.sh        (after scripts/docs_tools.sh)
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
root="$PWD"
# The scratch repository below must not act on the one this runs in, as it would under a git hook.
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE
dir=tools/docs/selftest
vale=.tools/bin/vale
lychee=.tools/bin/lychee
markdownlint=tools/docs/node_modules/.bin/markdownlint-cli2
failed=0

# expect ok|refuse NAME PATTERN COMMAND...: run the command and compare its verdict. A refusal
# must also say PATTERN, so a check that failed for another reason (a configuration it could not
# read, a tool that did not start) does not count as the refusal that was wanted.
expect() {
  local want=$1 name=$2 pattern=$3 out
  shift 3
  if out="$("$@" 2>&1)"; then got=ok; else got=refuse; fi
  if [ "$got" != "$want" ]; then
    echo "  WRONG    $name: wanted $want, got $got" >&2
    failed=1
  elif [ "$want" = refuse ] && ! printf '%s' "$out" | grep -q -E "$pattern"; then
    echo "  WRONG    $name: refused, but not with /$pattern/:" >&2
    printf '%s\n' "$out" | head -5 | sed 's/^/             /' >&2
    failed=1
  else
    echo "  ok       $name ($want)"
  fi
}

# markdownlint-cli2 lints the files it is named, with the repository's configuration.
lint_markdown() { "$markdownlint" --no-globs "$@"; }

python="${PYTHON:-python3}"

# The pages that markdownlint-cli2 reads when it is run in DIR. It says how many, and a glob
# that matched nothing would read none, lint nothing and pass.
pages_read() {
  (cd "$1" && "$root/$markdownlint" 2>&1) | sed -n 's/^Linting: \([0-9][0-9]*\) file.*/\1/p'
}
equal() { [ "$1" = "$2" ] || { echo "wanted $2, got ${1:-nothing}"; return 1; }; }

expect ok     "prose, the good page"        -                        "$vale" "$dir/good.md"
expect refuse "prose, a wrong name"         'Flux\.Names'            "$vale" "$dir/bad-prose.md"
expect refuse "prose, a Latin abbreviation" 'Flux\.Latin'            "$vale" "$dir/bad-prose.md"
expect ok     "structure, the good page, with a line the configuration lets run long" - lint_markdown "$dir/good.md"
expect refuse "structure, a skipped level"  'MD001'                  lint_markdown "$dir/bad-structure.md"
expect refuse "structure, a bare fence"     'MD040'                  lint_markdown "$dir/bad-structure.md"
expect ok     "links, the good page"        -                        "$lychee" --offline --no-progress --config lychee.toml "$dir/good.md"
expect refuse "links, a missing file"       'nope\.md'               "$lychee" --offline --no-progress --config lychee.toml "$dir/bad-link.md"
expect refuse "links, a missing anchor"     'no-such-heading'        "$lychee" --offline --no-progress --config lychee.toml "$dir/bad-link.md"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# Every page the configuration names is read, and a configuration whose glob matches nothing
# is told apart from it.
expected_pages="$(git ls-files --cached --others --exclude-standard -- README.md CONTRIBUTING.md 'docs/*.md' |
  grep -vc '^docs/reference/errors/')"
mkdir "$tmp/noglob"
printf 'globs:\n  - "nothing/*.md"\n' > "$tmp/noglob/.markdownlint-cli2.yaml"
expect ok     "structure, every page is read"          -         equal "$(pages_read .)" "$expected_pages"
expect refuse "structure, a glob that matches nothing" 'wanted'  equal "$(pages_read "$tmp/noglob")" "$expected_pages"

# The dashes are written here, as bytes, so that no file of the repository holds one.
printf '# A page\n\nAn em dash \xe2\x80\x94 in a sentence.\n' > "$tmp/dashes.md"
printf '# A page\n\nAn en dash \xe2\x80\x93 in a sentence.\n' > "$tmp/endash.md"
expect refuse "prose, an em dash"          'Flux\.Dashes'               "$vale" "$tmp/dashes.md"
expect refuse "prose, an en dash"          'Flux\.Dashes'               "$vale" "$tmp/endash.md"

# The reading grade is a warning, and a warning never fails a run, so a case says whether the rule
# speaks (`warn`) or stays silent (`quiet`). A silent case also needs Vale to have exited cleanly
# and to say how many pages it read, so that a tool that did not start is not taken for a page that
# passed. The pages sit in a copy of the configuration at the path that its sections are matched
# against: the one hard page is held where .vale.ini names the path and let go where it does not.
expect_alert() {
  local want=$1 name=$2 pattern=$3 out status=0
  shift 3
  out="$("$@" 2>&1)" || status=$?
  if [ "$status" -ne 0 ]; then
    echo "  WRONG    $name: the check ended with status $status" >&2
    failed=1
  elif [ "$want" = warn ] && ! printf '%s' "$out" | grep -q -E "$pattern"; then
    echo "  WRONG    $name: wanted /$pattern/, got none" >&2
    failed=1
  elif [ "$want" = quiet ] && printf '%s' "$out" | grep -q -E "$pattern"; then
    echo "  WRONG    $name: wanted no /$pattern/, got:" >&2
    printf '%s\n' "$out" | head -5 | sed 's/^/             /' >&2
    failed=1
  elif [ "$want" = quiet ] && ! printf '%s' "$out" | grep -q -E ' in [1-9][0-9]* files?\.'; then
    echo "  WRONG    $name: the check read no page" >&2
    failed=1
  else
    echo "  ok       $name ($want)"
  fi
}
reading="$tmp/reading"
mkdir "$reading"
cp -R .vale.ini .vale "$reading/"
vale_page() {  # SOURCE PATH: Vale on a copy of SOURCE at PATH, inside the copied configuration
  mkdir -p "$reading/$(dirname "$2")"
  cp "$1" "$reading/$2"
  (cd "$reading" && "$root/$vale" "$2")
}
for path in README.md docs/README.md docs/adr/README.md docs/spec/README.md docs/reference/glossary.md \
  docs/tutorial/hard.md docs/how-to/hard.md docs/explanation/hard.md; do
  expect_alert warn  "prose, a hard page at $path"  'Flux\.ReadingLevel' vale_page "$dir/bad-reading.md" "$path"
done
for path in CONTRIBUTING.md docs/RELEASING.md docs/adr/0001-hard.md docs/spec/HARD-SPEC.md docs/research/hard.md \
  docs/reference/cli/hard.md docs/reference/errors/hard.md; do
  expect_alert quiet "prose, a hard page at $path, which is not held to a grade" 'Flux\.ReadingLevel' \
    vale_page "$dir/bad-reading.md" "$path"
done
expect_alert quiet "prose, the good page, where a grade is held" 'Flux\.ReadingLevel' \
  vale_page "$dir/good.md" docs/tutorial/good.md

# The citation check names each way the file can disagree with the project, accepts a
# pre-release cut, and refuses a tag that is not the version and a tag newer than the file.
# Each case is a copy of this repository's own files with one thing changed. `--tag ""` keeps
# the run from reading GITHUB_REF.
citation_case() {  # NAME SED-SCRIPT: the three files, with CITATION.cff edited by the script
  mkdir "$tmp/$1"
  cp CHANGELOG.md pyproject.toml "$tmp/$1/"
  sed "$2" CITATION.cff > "$tmp/$1/CITATION.cff"
}
citation_case version 's/^version: ".*"$/version: "0.0.1"/'
citation_case date    's/^date-released: .*$/date-released: "2000-01-01"/'
citation_case licence 's/^license: .*$/license: MIT/'
check_citation() { "$python" scripts/check_citation.py --tag "" "$@"; }
expect ok     "citation, this repository"     -                    check_citation
expect refuse "citation, the wrong version"   'names version'      check_citation --root "$tmp/version"
expect refuse "citation, the wrong date"      'date-released'      check_citation --root "$tmp/date"
expect refuse "citation, the wrong licence"   'licence'            check_citation --root "$tmp/licence"
expect refuse "citation, the wrong tag"       'this is tag'        "$python" scripts/check_citation.py --tag v0.0.1
expect refuse "citation, a tag that is no release tag" 'not a release tag' "$python" scripts/check_citation.py --tag 0.17.1

# A release candidate, written the way docs/RELEASING.md allows, is a version like any other.
date="$(grep '^date-released:' CITATION.cff | grep -o '[0-9]\{4\}-[0-9]\{2\}-[0-9]\{2\}')"
mkdir "$tmp/candidate"
sed 's/^version = ".*"$/version = "0.99.0rc1"/' pyproject.toml > "$tmp/candidate/pyproject.toml"
sed 's/^version: ".*"$/version: "0.99.0rc1"/' CITATION.cff > "$tmp/candidate/CITATION.cff"
awk -v d="$date" '/^## [0-9]/ && !done { print "## 0.99.0rc1 - " d; print ""; print "- A candidate."; print ""; done = 1 } { print }' \
  CHANGELOG.md > "$tmp/candidate/CHANGELOG.md"
expect ok     "citation, a release candidate"      -               check_citation --root "$tmp/candidate"
expect ok     "citation, the tag of a release candidate" -         "$python" scripts/check_citation.py --root "$tmp/candidate" --tag v0.99.0rc1

# A tag newer than the version, final or candidate, even one on a branch HEAD does not hold.
mkdir "$tmp/tagged"
cp CHANGELOG.md pyproject.toml CITATION.cff "$tmp/tagged/"
git init -q "$tmp/tagged" 2> /dev/null
git -C "$tmp/tagged" add -A
git -C "$tmp/tagged" -c commit.gpgsign=false -c user.name=guard -c user.email=guard commit -q -m guard
expect ok     "citation, a checkout with no release tag" -         check_citation --root "$tmp/tagged"
git -C "$tmp/tagged" tag v99.0.0rc1
expect refuse "citation, a newer release candidate tag" 'is newer than' check_citation --root "$tmp/tagged"

if [ "$failed" -ne 0 ]; then
  echo "docs_guards: a check did not do what it is for" >&2
  exit 1
fi
echo "docs_guards: every check refuses what it should and accepts what it should"
