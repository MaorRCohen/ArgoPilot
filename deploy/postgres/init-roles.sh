#!/bin/bash
# Runs once, when the pgdata volume is first created (the postgres image runs /docker-entrypoint-initdb.d/*.sh).
# registry_owner (POSTGRES_USER) owns the tables. This creates the login role the API uses. setup_db.py then grants it
# SELECT, INSERT, UPDATE, DELETE. The password comes from REGISTRY_APP_PASSWORD (set on the db service in compose.yaml).
: "${REGISTRY_APP_PASSWORD:?REGISTRY_APP_PASSWORD is not set (see .env.example)}"
psql -v ON_ERROR_STOP=1 -v app_password="$REGISTRY_APP_PASSWORD" --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
CREATE ROLE registry_app LOGIN PASSWORD :'app_password';
EOSQL
