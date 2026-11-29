#!/usr/bin/env bash
# Starts registry-service for the end-to-end tests, on a fresh copy of the demo data in a temp folder.
# The real registry.db is never opened. Usage: bash tests/start-registry.sh PORT
set -euo pipefail

port="$1"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
registry="$here/../../registry-service"
work="$(mktemp -d)"

bash "$registry/seed_registry.sh" "$work/registry.db"

cd "$registry"
export DATABASE_URL="sqlite:///$work/registry.db"
uv run --locked --no-build uvicorn main:app --host 127.0.0.1 --port "$port"
