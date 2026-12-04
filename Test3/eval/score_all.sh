#!/bin/zsh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BASE="$(cat "$ROOT/Test3/eval/ablation_base_sha.txt")"
OUT="$ROOT/Test3/eval/ablation_scores.jsonl"
: > "$OUT"
for task in be fe; do
  TASK="${task:u}"
  for cond in a b c; do
    for rep in 1 2 3; do
      wt="$ROOT/.worktrees/${task}-${cond}-${rep}"
      python3 "$ROOT/Test3/scripts/ablation_score.py" "$wt" "$TASK" "$BASE" >> "$OUT"
    done
  done
done
echo "wrote $OUT"
