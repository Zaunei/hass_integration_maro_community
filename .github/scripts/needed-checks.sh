#!/usr/bin/env bash
# Print which checks a commit still needs, as GitHub job outputs (validate=…, tests=…).
#
# A check is not needed when its latest run on the same content passed, e.g. in
# the pull request that was just merged, or before a release commit, which only
# changes the version in the manifest. If in doubt, the check runs.
#
# Usage: GITHUB_REPOSITORY=owner/repo needed-checks.sh [commit]
set -euo pipefail

commit=${1:-HEAD}
manifest=custom_components/maro_community/manifest.json

# What the result of each check depends on. Keep the tests in step with the
# paths in tests.yml.
validate_paths=(.)
tests_paths=(
  custom_components
  tests
  "requirements_test*.txt"
  pyproject.toml
  .github/workflows/tests.yml
)

manifest_without_version() {
  git show "$1:$manifest" | sed '/^ *"version":/d'
}

same_content() {
  local other=$1
  shift
  git diff --quiet "$other" "$commit" -- "$@" ":!$manifest" &&
    [ "$(manifest_without_version "$other")" = "$(manifest_without_version "$commit")" ]
}

# Newest first. Cancelled, skipped and unfinished runs say nothing about the content.
if ! runs=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs?per_page=100" --jq '
  .workflow_runs[]
  | select(.conclusion == "success" or .conclusion == "failure")
  | [(.path | split("/") | last), .head_sha, .conclusion, .html_url] | @tsv'); then
  echo "::warning::Could not list the previous runs, running all checks" >&2
  runs=
fi

needed() {
  local check=$1 workflow sha conclusion url
  shift
  while IFS=$'\t' read -r workflow sha conclusion url; do
    # Checks and Release only pass when both checks passed or were not needed.
    case "$workflow" in
      "$check.yml" | checks.yml | release.yml) ;;
      *) continue ;;
    esac
    git cat-file -e "$sha^{commit}" 2>/dev/null || continue
    same_content "$sha" "$@" || continue
    echo "$check: $conclusion on the same content in $url" >&2
    [ "$conclusion" = success ] && echo false || echo true
    return
  done <<<"$runs"
  echo "$check: no previous run on the same content" >&2
  echo true
}

echo "validate=$(needed validate "${validate_paths[@]}")"
echo "tests=$(needed tests "${tests_paths[@]}")"
