#!/usr/bin/env bash
# ==============================================================================
# run_full_eval.sh: Run the full 167-case golden set evaluation for SupportFlow
#
# Usage:
#   ./scripts/run_full_eval.sh                       # Default: router mode with judge
#   ./scripts/run_full_eval.sh hybrid                # Hybrid routing mode
#   ./scripts/run_full_eval.sh agent                 # Agent routing mode
#   ./scripts/run_full_eval.sh router --no-judge     # Faster run (skips LLM judge)
#   ./scripts/run_full_eval.sh hybrid --update-baseline # Update committed baseline
#
# Results are saved to:
#   - evaluation/results/golden_latest.md  (Markdown summary table)
#   - evaluation/results/golden_latest.json (Full machine-readable run metrics)
#   - evaluation/results/golden_progress.jsonl (Step-by-step resumable progress)
# ==============================================================================
set -eo pipefail

# Navigate to project root
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# 1. Select Python environment
if [ -f ".venv/bin/python3" ]; then
    PYTHON=".venv/bin/python3"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON="python3"
else
    echo "Error: Python 3 not found." >&2
    exit 1
fi

# 2. Configure Evaluation Database Port (detect Docker port 55433 vs standard 5432)
if [ -z "${EVAL_DATABASE_URL:-}" ]; then
    PORT=5432
    if nc -z localhost 55433 2>/dev/null; then
        PORT=55433
    fi
    export EVAL_DATABASE_URL="postgresql://supportflow_user:supportflow_password@localhost:${PORT}/supportflow_eval"
fi

# 3. Determine routing mode and extra flags
ROUTING_MODE="${1:-router}"
shift || true
EXTRA_ARGS=("$@")

# If the first argument looked like a flag (starts with --), default mode to router
if [[ "$ROUTING_MODE" == --* ]]; then
    EXTRA_ARGS=("$ROUTING_MODE" "${EXTRA_ARGS[@]}")
    ROUTING_MODE="router"
fi

echo "================================================================="
echo " Starting Full Golden Eval Run (167 cases)"
echo " Mode:     $ROUTING_MODE"
echo " Database: $EVAL_DATABASE_URL"
echo " Options:  --resume ${EXTRA_ARGS[*]:-}"
echo " Output:   evaluation/results/golden_latest.md"
echo "================================================================="

# 4. Run with caffeinate (prevents macOS sleep during long evaluation sweeps)
RUNNER="eval"
if command -v caffeinate >/dev/null 2>&1; then
    RUNNER="caffeinate -i"
fi

$RUNNER "$PYTHON" -m evaluation.golden_eval \
    --routing-mode "$ROUTING_MODE" \
    --resume \
    ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}

echo ""
echo "✓ Full Golden Eval complete!"
echo "Report generated at: evaluation/results/golden_latest.md"
