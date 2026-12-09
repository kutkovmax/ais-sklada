#!/bin/sh
set -eu

: "${POSTGRES_HOST:=db}"
: "${POSTGRES_PORT:=5432}"
: "${POSTGRES_DB:=warehouse}"
: "${POSTGRES_USER:=warehouse}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}"
: "${WAREHOUSE_API_USER:=warehouse_api}"
: "${WAREHOUSE_API_PASSWORD:?WAREHOUSE_API_PASSWORD must be set}"
: "${WAREHOUSE_SCHEMA:=warehouse}"
: "${WAREHOUSE_SEED_DEMO:=false}"

export PGHOST="$POSTGRES_HOST"
export PGPORT="$POSTGRES_PORT"
export PGDATABASE="$POSTGRES_DB"
export PGUSER="$POSTGRES_USER"
export PGPASSWORD="$POSTGRES_PASSWORD"

export WAREHOUSE_DSN="host=${POSTGRES_HOST} port=${POSTGRES_PORT} dbname=${POSTGRES_DB} user=${POSTGRES_USER}"

echo "[db-init] Ensuring unprivileged API role '${WAREHOUSE_API_USER}' exists..."
psql -v ON_ERROR_STOP=1 \
     -v api_role="$WAREHOUSE_API_USER" \
     -v api_password="$WAREHOUSE_API_PASSWORD" \
     -v db_name="$POSTGRES_DB" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT', :'api_role', :'api_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'api_role') \gexec

SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT', :'api_role', :'api_password') \gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'db_name', :'api_role') \gexec
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SQL

echo "[db-init] Applying migrations to schema '${WAREHOUSE_SCHEMA}'..."
python -m warehouse_db --schema "$WAREHOUSE_SCHEMA" migrate

echo "[db-init] Granting API permissions via db/maintenance/grant_api.sql..."
psql -v ON_ERROR_STOP=1 \
     -v schema="$WAREHOUSE_SCHEMA" \
     -v api_role="$WAREHOUSE_API_USER" \
     -f db/maintenance/grant_api.sql

if [ "$WAREHOUSE_SEED_DEMO" = "true" ]; then
    echo "[db-init] Seeding demo catalogs and users into schema '${WAREHOUSE_SCHEMA}' (idempotent)..."
    python -m warehouse_api.seed --schema "$WAREHOUSE_SCHEMA"
fi

echo "[db-init] Initialization completed successfully."
