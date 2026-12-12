# SupportFlow public demo: one container for a Hugging Face Docker Space.
#
# Runs PostgreSQL 16 + pgvector, Redis, the migrate step, the ticket worker and
# the API (which also serves the built frontend) on port 7860. All state lives
# inside the container, so a restart resets the demo. The production layout
# (separate services) stays in the repository's Dockerfile and docker-compose.yml.
#
# Used two ways (build context = repository root):
#   Google Cloud Run: point the build at deploy/huggingface/Dockerfile (Cloud Run sets PORT)
#   Hugging Face Space: scripts/deploy_hf_space.sh copies it to the Space root (PORT 7860)

# ── 1. frontend ───────────────────────────────────────────────────────
FROM node:22-slim AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# '' = call the API on the same origin
RUN VITE_API_URL= npm run build

# ── 2. runtime ────────────────────────────────────────────────────────
# The pgvector image is Debian with PostgreSQL 16 + pgvector (HNSW) installed.
FROM pgvector/pgvector:pg16

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv redis-server tini curl \
    && rm -rf /var/lib/apt/lists/*

# Spaces run the container as uid 1000
RUN useradd -m -u 1000 user
ENV HOME=/home/user \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:/usr/lib/postgresql/16/bin:$PATH \
    HF_HOME=/home/user/.cache/huggingface \
    PYTHONUNBUFFERED=1

RUN python3 -m venv /opt/venv && chown -R user:user /opt/venv
USER user
WORKDIR /app

# CPU-only torch first: the default wheel bundles CUDA (~2 GB) that is never used
COPY --chown=user requirements.txt .
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements.txt

# Bake both retrieval models into the image so startup needs no download
RUN python -c "from sentence_transformers import SentenceTransformer, CrossEncoder; \
SentenceTransformer('all-MiniLM-L6-v2'); CrossEncoder('BAAI/bge-reranker-base')"

COPY --chown=user app/ ./app/
COPY --chown=user evaluation/ ./evaluation/
COPY --chown=user knowledge_base/ ./knowledge_base/
COPY --chown=user alembic.ini ./
COPY --chown=user alembic/ ./alembic/
COPY --chown=user --from=frontend /frontend/dist ./frontend/dist
COPY --chown=user deploy/huggingface/start.sh ./start.sh

# Demo defaults; override any of them in the Space settings (Variables).
ENV DEMO_MODE=1 \
    FRONTEND_DIST=/app/frontend/dist \
    ENVIRONMENT=demo \
    OBSERVABILITY_ENABLED=false \
    HF_HUB_OFFLINE=1 \
    RAG_RERANK=1 \
    LLM_PROVIDERS=groq,gemini \
    RATE_LIMIT_ENABLED=1 \
    RATE_LIMIT_PER_MINUTE=6 \
    DEMO_SANDBOXES_PER_HOUR=6 \
    REDIS_HOST=127.0.0.1 \
    REDIS_PORT=6379 \
    PGDATA=/home/user/pgdata

EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s \
    CMD curl -fs "http://127.0.0.1:${PORT:-7860}/health/live" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["bash", "/app/start.sh"]
