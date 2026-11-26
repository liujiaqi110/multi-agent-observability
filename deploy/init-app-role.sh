#!/bin/sh
# Runs once at first database initialisation (docker-entrypoint-initdb.d). Creates the NON-superuser application
# role used by the API and workers, so PostgreSQL row-level security applies to them (superusers bypass RLS).
# Migrations run as the owner role ($POSTGRES_USER); the app role only gets DML on tables created by the owner.
set -eu
: "${MAO_APP_DB_PASSWORD:?MAO_APP_DB_PASSWORD must be set}"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE mao_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD '${MAO_APP_DB_PASSWORD}';
GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO mao_app;
GRANT USAGE ON SCHEMA public TO mao_app;
ALTER DEFAULT PRIVILEGES FOR ROLE ${POSTGRES_USER} IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO mao_app;
ALTER DEFAULT PRIVILEGES FOR ROLE ${POSTGRES_USER} IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO mao_app;
GRANT CONNECT ON DATABASE mao_ground_truth TO mao_app;
SQL
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname mao_ground_truth <<SQL
GRANT USAGE, CREATE ON SCHEMA public TO mao_app;
SQL
