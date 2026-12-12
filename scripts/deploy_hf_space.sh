#!/usr/bin/env bash
# Publish the committed code (HEAD) to the SupportFlow demo Space on Hugging Face.
#
# One-time setup:
#   pip install -U huggingface_hub && hf auth login          # token with write access
#   create the Space on huggingface.co (SDK: Docker, blank template), then in its Settings:
#     Secrets:   GROQ_API_KEY   (or GROQ_API_KEYS=key1,key2 for more daily quota)
#                GEMINI_API_KEY (failover when Groq is rate-limited)
#                JWT_SECRET     (optional; a random one is generated per boot)
#     Variables: optional overrides, e.g. RATE_LIMIT_PER_MINUTE, DEMO_SANDBOXES_PER_HOUR,
#                TOKEN_BUDGET_PER_DAY, RAG_RERANK=0 to skip the re-ranker
#
# Usage:  scripts/deploy_hf_space.sh <user>/<space>
set -euo pipefail

SPACE="${1:?usage: $0 <user>/<space>}"
ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

if [ -n "$(git -C "$ROOT" status --porcelain -- app frontend/src deploy knowledge_base requirements.txt)" ]; then
  echo "Uncommitted changes in deployed paths: commit them first (only HEAD is uploaded)." >&2
  exit 1
fi

# Only committed files: .env, local data and node_modules can never be uploaded.
git -C "$ROOT" archive HEAD | tar -x -C "$STAGE"
# A Space builds the Dockerfile at its root and reads its config from README front matter.
cp "$ROOT/deploy/huggingface/Dockerfile" "$STAGE/Dockerfile"
cp "$ROOT/deploy/huggingface/README.md" "$STAGE/README.md"
# Not needed to run the demo; keeps the Space repo small.
rm -rf "$STAGE/docs" "$STAGE/tests" "$STAGE/.github" "$STAGE/scripts" \
       "$STAGE/docker-compose.yml" "$STAGE/DEPLOYMENT.md" "$STAGE/evaluation/results"

hf upload "$SPACE" "$STAGE" . --repo-type space \
  --commit-message "Deploy $(git -C "$ROOT" rev-parse --short HEAD)"
echo "Deployed: https://huggingface.co/spaces/$SPACE"
