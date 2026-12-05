#!/usr/bin/env bash
# The laptop's copy of the cloud bots' state. The bots run on GitHub Actions; this keeps trader/ (for the
# live view on 127.0.0.1:8765 and for Claude in a local session) in step with their state branches.
#
#   ci/laptop-sync.sh pull             copy state-nse into trader/ and state-global into trader/global/
#   ci/laptop-sync.sh push FILE...     publish local edits of these files (paths under trader/) to their branch
#
# It uses its own git index per branch, so the repository's own index and branch are never touched, and
# files that are only on the laptop (research, watchlists, the global price bars) are left alone.
set -euo pipefail
cd "$(dirname "$0")/.."

dir_of() { case "$1" in state-nse) echo trader ;; state-global) echo trader/global ;; esac; }

pull_one() {
  local branch=$1 dir; dir=$(dir_of "$1")
  git fetch --quiet origin "$branch"
  mkdir -p "$dir"
  GIT_INDEX_FILE=".git/$branch.index" git read-tree "origin/$branch"
  GIT_INDEX_FILE=".git/$branch.index" git --work-tree="$dir" checkout-index --all --force
}

push_files() {
  local branch=$1; shift
  local dir; dir=$(dir_of "$branch")
  for attempt in 1 2 3; do
    git fetch --quiet origin "$branch"
    local idx=".git/$branch.push.index"
    GIT_INDEX_FILE=$idx git read-tree "origin/$branch"
    local rel=()
    for f in "$@"; do rel+=("${f#"$dir"/}"); done
    # the work tree is the state folder, so its own .gitignore applies (not the code branch's, which ignores trader/)
    (export GIT_DIR="$PWD/.git" GIT_INDEX_FILE="$PWD/$idx"; cd "$dir" && git --work-tree=. add -- "${rel[@]}")
    local tree commit
    tree=$(GIT_INDEX_FILE=$idx git write-tree)
    rm -f "$idx"
    if [ "$tree" = "$(git rev-parse "origin/$branch^{tree}")" ]; then
      echo "nothing to publish on $branch"
      return 0
    fi
    commit=$(git commit-tree "$tree" -p "origin/$branch" -m "state: edited on the laptop ($*)")
    if git push --quiet origin "$commit:refs/heads/$branch"; then
      echo "published to $branch: $*"
      return 0
    fi
    sleep 5
  done
  echo "could not publish to $branch" >&2
  return 1
}

case "${1:-pull}" in
  pull)
    pull_one state-nse
    pull_one state-global
    ;;
  push)
    shift
    [ $# -gt 0 ] || { echo "usage: ci/laptop-sync.sh push FILE..." >&2; exit 2; }
    nse=() glob=()
    for f in "$@"; do
      case "$f" in
        trader/global/*) glob+=("$f") ;;
        trader/*) nse+=("$f") ;;
        *) echo "not a state file: $f" >&2; exit 2 ;;
      esac
    done
    [ ${#nse[@]} -eq 0 ] || push_files state-nse "${nse[@]}"
    [ ${#glob[@]} -eq 0 ] || push_files state-global "${glob[@]}"
    ;;
  *)
    echo "usage: ci/laptop-sync.sh pull | push FILE..." >&2
    exit 2
    ;;
esac
