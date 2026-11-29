-- Deploy metadata. A 'seeded' row says the seed rows were written, so setup_db.py does not write them again.
-- Idempotent. Runs on SQLite and PostgreSQL: seed_registry.sh and setup_db.py apply it.
CREATE TABLE IF NOT EXISTS deploy_meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);
