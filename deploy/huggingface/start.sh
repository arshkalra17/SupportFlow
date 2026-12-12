#!/usr/bin/env bash
# Start the whole SupportFlow demo inside one container:
#   PostgreSQL (localhost only) → Redis (localhost only) → migrate → worker → API on $PORT
# PORT is set by Cloud Run (8080); a Hugging Face Space uses the default 7860.
# Only that port is exposed. State is not persisted: a restart is a reset.
set -euo pipefail

log() { echo "[start] $*"; }

DB_USER=supportflow_user
DB_NAME=supportflow
# A fresh database every boot, so a per-boot password is enough.
DB_PASSWORD="$(head -c 18 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')"
export DATABASE_URL="postgresql://${DB_USER}:${DB_PASSWORD}@127.0.0.1:5432/${DB_NAME}"

# Tokens are only valid for this boot's database anyway; never fall back to
# the code's development default.
if [ -z "${JWT_SECRET:-}" ]; then
  JWT_SECRET="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')"
  log "JWT_SECRET not set: generated one for this boot."
fi
export JWT_SECRET

if [ -z "${GROQ_API_KEY:-}${GROQ_API_KEYS:-}${GEMINI_API_KEY:-}" ]; then
  log "WARNING: no GROQ_API_KEY / GEMINI_API_KEY secret set: chat requests will fail."
fi

# ── PostgreSQL ────────────────────────────────────────────────────────
log "Initialising PostgreSQL in $PGDATA"
rm -rf "$PGDATA"
initdb -D "$PGDATA" -U postgres --auth-local=trust --auth-host=scram-sha-256 >/dev/null
pg_ctl -D "$PGDATA" -l "$HOME/postgres.log" -w \
  -o "-c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp -c max_connections=60" start
psql -h /tmp -U postgres -v ON_ERROR_STOP=1 -q \
  -c "CREATE USER ${DB_USER} PASSWORD '${DB_PASSWORD}'" \
  -c "CREATE DATABASE ${DB_NAME} OWNER ${DB_USER}" \
  -d postgres
psql -h /tmp -U postgres -d "$DB_NAME" -q -c "CREATE EXTENSION IF NOT EXISTS vector"

# ── Redis ─────────────────────────────────────────────────────────────
log "Starting Redis"
redis-server --bind 127.0.0.1 --port "$REDIS_PORT" --save "" --appendonly no \
  --maxmemory 128mb --maxmemory-policy allkeys-lru --daemonize yes \
  --logfile "$HOME/redis.log" --dir "$HOME"
until redis-cli -p "$REDIS_PORT" ping >/dev/null 2>&1; do sleep 0.2; done

# ── Schema, knowledge base, checkpoint tables ─────────────────────────
log "Running migrations and indexing the knowledge base"
python -m app.migrate

# ── Ticket worker (restarted if it exits) ─────────────────────────────
(
  while true; do
    python -m app.worker || log "worker exited ($?), restarting in 2s"
    sleep 2
  done
) &

# ── API + frontend ────────────────────────────────────────────────────
PORT="${PORT:-7860}"
log "Starting API on :$PORT"
exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT" \
  --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 10
