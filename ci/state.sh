#!/usr/bin/env bash
# The bots' state lives on its own branch, one per bot, so code and paper records never mix:
#   state-nse     -> trader/          (the NSE bot: archive, ledger, account, registry, moods, reports)
#   state-global  -> trader/global/   (the gold and Bitcoin bot; its price bars live in the Actions cache)
#
#   ci/state.sh pull BRANCH DIR         check the branch out into DIR (a git worktree)
#   ci/state.sh push BRANCH DIR MSG     commit DIR and push it, retrying over a concurrent push
set -euo pipefail

cmd=$1 branch=$2 dir=$3
bot_name="github-actions[bot]"
bot_mail="41898282+github-actions[bot]@users.noreply.github.com"

case "$cmd" in
  pull)
    git fetch --quiet --depth=1 origin "$branch"
    git worktree add --quiet --detach "$dir" FETCH_HEAD
    ;;
  push)
    msg=${4:-"state: $(date -u +%FT%TZ)"}
    cd "$dir"
    git add -A
    if git diff --cached --quiet; then
      echo "state: nothing new on $branch"
      exit 0
    fi
    git -c user.name="$bot_name" -c user.email="$bot_mail" commit --quiet -m "$msg"
    for attempt in 1 2 3 4 5; do
      if git push --quiet origin "HEAD:refs/heads/$branch"; then
        echo "state: pushed $branch"
        exit 0
      fi
      git fetch --quiet origin "$branch"
      git -c user.name="$bot_name" -c user.email="$bot_mail" rebase --quiet FETCH_HEAD
      sleep $((attempt * 3))
    done
    echo "state: could not push $branch" >&2
    exit 1
    ;;
  *)
    echo "usage: ci/state.sh pull|push BRANCH DIR [MSG]" >&2
    exit 2
    ;;
esac
