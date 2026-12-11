#!/bin/zsh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE="$(cat "$ROOT/eval/ablation_base_sha.txt")"
OUT="$ROOT/eval/ablation_scores.jsonl"
: > "$OUT"
for task in be fe; do
  TASK="${task:u}"
  for cond in a b c; do
    for rep in 1 2 3; do
      wt="$ROOT/.worktrees/${task}-${cond}-${rep}"
      python3 "$ROOT/eval/ablation_score.py" "$wt" "$TASK" "$BASE" >> "$OUT"
    done
  done
done
echo "wrote $OUT"
