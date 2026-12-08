#!/bin/zsh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
mkdir -p .worktrees
git check-ignore -q .worktrees || {
  echo ".worktrees/ is not ignored" >&2
  exit 1
}

HEAD_SHA="$(git rev-parse HEAD)"
echo "$HEAD_SHA" > Test3/eval/ablation_base_sha.txt

apply_a() {
  local wt="$1"
  printf '\n<!-- CANARY_A_FULL -->\n' >> "$wt/Test3/AGENTS.md"
  printf '\n<!-- CANARY_A_FULL -->\n' >> "$wt/Test3/frontend/AGENTS.md"
}

apply_b_be() {
  local wt="$1"
  cp "$ROOT/Test3/eval/variants/B-backend-AGENTS.md" "$wt/Test3/AGENTS.md"
  rm -f "$wt/Test3/frontend/AGENTS.md"
}

apply_b_fe() {
  local wt="$1"
  cp "$ROOT/Test3/eval/variants/B-frontend-AGENTS.md" "$wt/Test3/AGENTS.md"
  printf '\n<!-- CANARY_B_DOMAIN -->\n' >> "$wt/Test3/frontend/AGENTS.md"
}

apply_c() {
  local wt="$1"
  cp "$ROOT/Test3/eval/variants/C-AGENTS.md" "$wt/Test3/AGENTS.md"
  rm -f "$wt/Test3/frontend/AGENTS.md"
}

for task in be fe; do
  for cond in a b c; do
    for rep in 1 2 3; do
      name="${task}-${cond}-${rep}"
      wt="$ROOT/.worktrees/$name"
      if git worktree list --porcelain | grep -q " $wt\$"; then
        git worktree remove --force "$wt"
      fi
      rm -rf "$wt"
      git worktree add --detach "$wt" HEAD >/dev/null
      case "${task}-${cond}" in
        be-a|fe-a) apply_a "$wt" ;;
        be-b) apply_b_be "$wt" ;;
        fe-b) apply_b_fe "$wt" ;;
        be-c|fe-c) apply_c "$wt" ;;
      esac
      echo "ready $name"
    done
  done
done
echo "base $HEAD_SHA"
