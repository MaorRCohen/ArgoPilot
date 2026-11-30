#!/usr/bin/env bash
# Deploys the AgroPilot stack to this EC2 instance. CI runs it (the deploy job) as root, from the copy of this
# file in the commit being deployed, so a re-run of an old green deploy runs that commit's script and code.
#
#   deploy.sh <40-character commit sha>     needs in the environment: PG_OWNER_PASSWORD and PG_APP_PASSWORD
#                                          (secrets), AWS_S3_BUCKET, AWS_REGION and AWS_S3_BUCKET_OWNER (repository variables)
#
# Every step prints "installing X" or "X already present", and a re-run is safe. There is no automatic rollback:
# re-run an older green deploy to go back. A failed build never touches `current`.
set -Eeuo pipefail
trap 'echo "deploy.sh: failed at line $LINENO (exit $?)" >&2' ERR

ROOT=/opt/agropilot
REPO=$ROOT/repo                  # bare cache clone, fetched by the CI bootstrap
RELEASES=$ROOT/releases
SHARED=$ROOT/shared              # superuser password and the service .env files (root only)
PYTHON_DIR=$ROOT/python          # uv's Python installs: outside any home folder
NODE_DIR=$ROOT/node              # Node from the official tarball: outside any home folder
BACKUPS=$ROOT/backups
CURRENT=$ROOT/current
LOCK=/var/lock/agropilot-deploy.lock
MIN_FREE_BYTES=$((2 * 1024 * 1024 * 1024))
KEEP_RELEASES=3
KEEP_BACKUPS=7

UV_VERSION=0.13.6                # the version CI audits with
PG_IMAGE=postgres:16             # the major of our local PostgreSQL
PG_CONTAINER=agropilot-postgres
PG_VOLUME=agropilot-pgdata
PG_DATA_DIR=/var/lib/postgresql/data   # PostgreSQL 16 keeps its data here (18 and later: /var/lib/postgresql)
PG_PORT=5432
PG_DB=registry

OPEN_METEO_URL=https://api.open-meteo.com/v1/forecast

export UV_PYTHON_INSTALL_DIR=$PYTHON_DIR
UNITS=(agropilot-registry agropilot-weather agropilot-planner agropilot-frontend)
HEALTH_URLS=(
  "agropilot-registry http://127.0.0.1:8000/health"
  "agropilot-weather http://127.0.0.1:8001/health"
  "agropilot-planner http://127.0.0.1:8002/health"
  "agropilot-frontend http://127.0.0.1:3000/"
)

step() { printf '\n== %s\n' "$*"; }
log() { printf '   %s\n' "$*"; }
die() { printf 'deploy.sh: %s\n' "$*" >&2; exit 1; }

# Polls a command until it succeeds. Returns 1 at the time limit. The command's output is discarded.
wait_for() {
  local what=$1 limit=$2 start=$SECONDS
  shift 2
  until "$@" >/dev/null 2>&1; do
    if (( SECONDS - start >= limit )); then
      log "gave up after ${limit}s: $what"
      return 1
    fi
    sleep 2
  done
  log "ready: $what"
}

# A password goes into a URL and into SQL, so only characters that need no escaping are allowed.
check_secret() {
  local name=$1 value
  value=${!name:-}
  [[ -n $value ]] || die "$name is not set (GitHub environment secret, see README)"
  [[ $value =~ ^[A-Za-z0-9._~-]+$ ]] || die "$name has characters outside A-Z a-z 0-9 . _ ~ -"
}

# The photo bucket settings are repository variables (not secrets), passed in by the CI bootstrap.
# All missing names are reported together. The registry ignores a bad owner id, so it is checked here.
check_settings() {
  local name missing=()
  for name in AWS_S3_BUCKET AWS_REGION AWS_S3_BUCKET_OWNER; do
    [[ -n ${!name:-} ]] || missing+=("$name")
  done
  (( ${#missing[@]} == 0 )) || die "repository variables not set: ${missing[*]} (see README, Repository variables)"
  [[ $AWS_S3_BUCKET_OWNER =~ ^[0-9]{12}$ ]] || die "AWS_S3_BUCKET_OWNER must be the 12-digit AWS account id"
}

check_disk() {
  local free
  mkdir -p "$ROOT"
  free=$(df -P -B1 "$ROOT" | awk 'NR == 2 {print $4}')
  (( free >= MIN_FREE_BYTES )) || die "less than 2 GB free on $ROOT"
  log "$((free / 1024 / 1024)) MB free"
}

ensure_user() {
  if id agropilot >/dev/null 2>&1; then
    log "user agropilot already present"
  else
    log "installing user agropilot (no login, no home, no sudo)"
    useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin agropilot
  fi
}

ensure_dirs() {
  local dir
  for dir in "$RELEASES" "$SHARED" "$PYTHON_DIR" "$NODE_DIR" "$BACKUPS"; do
    if [[ -d $dir ]]; then
      log "$dir already present"
    else
      log "installing $dir"
      mkdir -p "$dir"
    fi
  done
  chmod 755 "$ROOT" "$RELEASES" "$PYTHON_DIR" "$NODE_DIR"
  chmod 700 "$SHARED" "$BACKUPS"
}

ensure_docker() {
  if command -v docker >/dev/null; then
    log "docker already present"
  else
    log "installing docker.io"
    apt-get update -q
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q docker.io
  fi
  if [[ $(systemctl is-enabled docker 2>/dev/null || true) == enabled ]]; then
    log "docker already enabled at boot"
  else
    log "enabling docker at boot"
    systemctl enable docker
  fi
  systemctl is-active --quiet docker || systemctl start docker
}

ensure_uv() {
  if [[ $(/usr/local/bin/uv --version 2>/dev/null || true) == "uv $UV_VERSION "* ]]; then
    log "uv $UV_VERSION already present"
    return
  fi
  local asset=uv-x86_64-unknown-linux-gnu.tar.gz base=https://github.com/astral-sh/uv/releases/download/$UV_VERSION
  local tmp
  tmp=$(mktemp -d)
  log "installing uv $UV_VERSION (release tarball, SHA256 checked)"
  curl -fsSL --proto '=https' --tlsv1.2 -o "$tmp/$asset" "$base/$asset"
  curl -fsSL --proto '=https' --tlsv1.2 -o "$tmp/$asset.sha256" "$base/$asset.sha256"
  (cd "$tmp" && sha256sum -c "$asset.sha256")
  tar -xzf "$tmp/$asset" -C "$tmp"
  install -m 0755 "$(find "$tmp" -type f -name uv -print -quit)" /usr/local/bin/uv
  rm -rf "$tmp"
}

ensure_node() {  # $1 = version from services/frontend/.nvmrc
  local version=$1 tarball base
  tarball="node-v$version-linux-x64.tar.xz"
  base="https://nodejs.org/dist/v$version"
  if [[ -x $NODE_DIR/bin/node && $("$NODE_DIR/bin/node" --version) == "v$version" ]]; then
    log "node v$version already present"
    return
  fi
  local tmp
  tmp=$(mktemp -d)
  log "installing node v$version (official tarball, SHA256 from SHASUMS256.txt)"
  curl -fsSL --proto '=https' --tlsv1.2 -o "$tmp/$tarball" "$base/$tarball"
  curl -fsSL --proto '=https' --tlsv1.2 -o "$tmp/SHASUMS256.txt" "$base/SHASUMS256.txt"
  (cd "$tmp" && grep -F "  $tarball" SHASUMS256.txt | sha256sum -c -)
  rm -rf "$NODE_DIR"
  mkdir "$NODE_DIR"
  tar -xJf "$tmp/$tarball" -C "$NODE_DIR" --strip-components=1
  rm -rf "$tmp"
}

build_services() {  # $1 = release folder
  local folder=$1 service
  for service in registry-service weather-service planner-service; do
    (cd "$folder/services/$service" && uv sync --locked --no-build)
  done
  (
    cd "$folder/services/frontend" || exit 1
    export PATH="$NODE_DIR/bin:$PATH" NEXT_TELEMETRY_DISABLED=1
    npm ci --ignore-scripts
    npm run build
    # The release is read-only at run time. Next.js writes its cache to .next/cache, so the link points at the
    # systemd CacheDirectory (agropilot-frontend), which systemd creates and makes writable.
    rm -rf .next/cache
    ln -s /var/cache/agropilot-frontend .next/cache
  )
}

ensure_release() {  # $1 = commit sha
  local sha=$1 dir
  dir=$RELEASES/$sha
  if [[ -f $dir/.complete ]]; then
    log "release $sha already present: reused"
    touch "$dir/.complete"   # the last use counts for keeping the newest releases
    return
  fi
  log "installing release $sha"
  rm -rf "$dir"
  mkdir "$dir"
  git --git-dir="$REPO" archive "$sha" | tar -x -C "$dir"
  build_services "$dir"
  chown -R ubuntu:agropilot "$dir"
  chmod -R u+rwX,go+rX,go-w "$dir"
  touch "$dir/.complete"
}

psql_admin() {  # SQL on stdin, as the superuser over the local socket of the container
  docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -q -At -v ON_ERROR_STOP=1
}

container_healthy() {
  [[ $(docker inspect -f '{{.State.Health.Status}}' "$PG_CONTAINER" 2>/dev/null || true) == healthy ]]
}

# TCP login as the superuser. It works only once initdb has finished and the real server has restarted:
# pg_isready and the local socket can answer earlier, while the temporary server is still running.
superuser_login() {
  PGPASSWORD=$(cat "$SHARED/pg-superuser") docker exec -e PGPASSWORD "$PG_CONTAINER" \
    psql -h 127.0.0.1 -U postgres -d postgres -Atq -c 'SELECT 1' >/dev/null
}

owner_login() {  # the login setup_db.py uses from the host, over TCP
  PGPASSWORD=$PG_OWNER_PASSWORD docker exec -e PGPASSWORD "$PG_CONTAINER" \
    psql -h 127.0.0.1 -U registry_owner -d "$PG_DB" -Atq -c 'SELECT 1' >/dev/null
}

ensure_postgres() {
  if [[ -s $SHARED/pg-superuser ]]; then
    log "superuser password already present"
  else
    log "installing superuser password (random, root only, never in GitHub)"
    (umask 077; openssl rand -hex 32 > "$SHARED/pg-superuser")
  fi
  if docker volume inspect "$PG_VOLUME" >/dev/null 2>&1; then
    log "volume $PG_VOLUME already present"
  else
    log "installing volume $PG_VOLUME"
    docker volume create "$PG_VOLUME" >/dev/null
  fi
  if docker image inspect "$PG_IMAGE" >/dev/null 2>&1; then
    log "image $PG_IMAGE already present"
  else
    log "installing image $PG_IMAGE"
    docker pull -q "$PG_IMAGE" >/dev/null
  fi
  if docker container inspect "$PG_CONTAINER" >/dev/null 2>&1; then
    log "container $PG_CONTAINER already present"
    if [[ $(docker inspect -f '{{.State.Running}}' "$PG_CONTAINER") != true ]]; then
      log "starting container $PG_CONTAINER"
      docker start "$PG_CONTAINER" >/dev/null
    fi
  else
    log "installing container $PG_CONTAINER (127.0.0.1:$PG_PORT only)"
    docker run -d --name "$PG_CONTAINER" --restart unless-stopped \
      -p "127.0.0.1:$PG_PORT:5432" \
      -v "$PG_VOLUME:$PG_DATA_DIR" \
      -v "$SHARED/pg-superuser:/run/secrets/pg-superuser:ro" \
      -e POSTGRES_PASSWORD_FILE=/run/secrets/pg-superuser \
      --health-cmd "pg_isready -U postgres" --health-interval 5s --health-timeout 5s --health-retries 10 \
      "$PG_IMAGE" >/dev/null
  fi
  wait_for "container $PG_CONTAINER healthy" 180 container_healthy || die "PostgreSQL is not healthy"
  wait_for "superuser login over TCP" 180 superuser_login || die "no superuser login over TCP"
}

ensure_role() {  # $1 = role, $2 = its password (already checked)
  local role=$1 password=$2
  if [[ $(echo "SELECT 1 FROM pg_roles WHERE rolname = '$role';" | psql_admin) == 1 ]]; then
    log "role $role already present"
  else
    log "installing role $role"
    echo "CREATE ROLE $role LOGIN;" | psql_admin
  fi
  printf "ALTER ROLE %s LOGIN PASSWORD '%s';\n" "$role" "$password" | psql_admin
  log "password of $role set from its GitHub secret"
}

db_exists() {
  [[ $(echo "SELECT 1 FROM pg_database WHERE datname = '$PG_DB';" | psql_admin) == 1 ]]
}

backup_database() {  # $1 = commit sha; keeps the newest $KEEP_BACKUPS
  local sha=$1 file stamp old
  local -a backups
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  file=$BACKUPS/registry-$stamp-$sha.dump
  log "backing up $PG_DB before the migrations: $file"
  (umask 077; docker exec "$PG_CONTAINER" pg_dump -U postgres -d "$PG_DB" -Fc > "$file.tmp")
  mv "$file.tmp" "$file"
  # Newest first; everything from the KEEP_BACKUPS+1-th on is removed.
  mapfile -t backups < <(find "$BACKUPS" -maxdepth 1 -name 'registry-*.dump' -printf '%T@ %p\n' | sort -rn | cut -d' ' -f2-)
  for old in "${backups[@]:KEEP_BACKUPS}"; do
    log "removing old backup $old"
    rm -f -- "$old"
  done
}

run_migrations() {  # $1 = release folder; setup_db.py runs migrations/*.sql and the seed (once) as registry_owner
  local folder=$1
  log "applying migrations and the seed as registry_owner"
  (
    cd "$folder/services/registry-service" || exit 1
    export DATABASE_URL="postgresql+psycopg://registry_app:${PG_APP_PASSWORD}@127.0.0.1:$PG_PORT/$PG_DB"
    export DATABASE_OWNER_URL="postgresql+psycopg://registry_owner:${PG_OWNER_PASSWORD}@127.0.0.1:$PG_PORT/$PG_DB"
    .venv/bin/python setup_db.py
  )
}

write_env() {  # $1 = file name in $SHARED. Read from stdin and written from scratch: owner agropilot, mode 600
  local name=$1 dest tmp
  dest=$SHARED/$name
  tmp=$(mktemp "$SHARED/.env.XXXXXX")
  cat > "$tmp"
  install -m 600 -o agropilot -g agropilot "$tmp" "$dest"
  rm -f "$tmp"
  log "wrote $dest"
}

write_env_files() {
  write_env registry-service.env <<EOF
DATABASE_URL=postgresql+psycopg://registry_app:${PG_APP_PASSWORD}@127.0.0.1:${PG_PORT}/${PG_DB}
AWS_S3_BUCKET=$AWS_S3_BUCKET
AWS_REGION=$AWS_REGION
AWS_S3_BUCKET_OWNER=$AWS_S3_BUCKET_OWNER
EOF
  write_env weather-service.env <<EOF
OPEN_METEO_BASE_URL=$OPEN_METEO_URL
EOF
  write_env planner-service.env <<EOF
REGISTRY_URL=http://127.0.0.1:8000
WEATHER_URL=http://127.0.0.1:8001
EOF
  write_env frontend.env <<EOF
REGISTRY_URL=http://127.0.0.1:8000
WEATHER_URL=http://127.0.0.1:8001
PLANNER_URL=http://127.0.0.1:8002
EOF
}

retire_old_registry_unit() {  # the manual setup's registry.service (it ran from /home/ubuntu/ArgoPilot)
  if systemctl cat registry.service >/dev/null 2>&1; then
    log "removing the old registry.service (manual setup)"
    systemctl disable --now registry.service >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/registry.service
    return 0
  fi
  log "old registry.service already absent"
  return 1
}

install_units() {  # $1 = release folder; daemon-reload only when a unit file changed
  local folder=$1 unit changed=0
  for unit in "${UNITS[@]}"; do
    if cmp -s "$folder/deploy/systemd/$unit.service" "/etc/systemd/system/$unit.service"; then
      log "$unit.service already present"
    else
      log "installing $unit.service"
      install -m 644 "$folder/deploy/systemd/$unit.service" "/etc/systemd/system/$unit.service"
      changed=1
    fi
    systemctl enable --quiet "$unit.service"
  done
  if retire_old_registry_unit; then changed=1; fi
  if (( changed )); then
    systemctl daemon-reload
    log "daemon-reload"
  fi
}

switch_current() {  # $1 = release folder; only after a complete build. Atomic: a temporary link, then rename
  local folder=$1
  ln -sfn "$folder" "$CURRENT.new"
  mv -T "$CURRENT.new" "$CURRENT"
  log "current -> $folder"
}

restart_services() {
  local unit
  for unit in "${UNITS[@]}"; do
    systemctl restart "$unit.service"
    log "restarted $unit.service"
  done
}

check_health() {
  local entry unit url
  for entry in "${HEALTH_URLS[@]}"; do
    read -r unit url <<<"$entry"
    if ! wait_for "$unit answers on $url" 60 curl -fsS -o /dev/null --max-time 3 "$url"; then
      journalctl -u "$unit.service" -n 40 --no-pager >&2 || true
      die "$unit did not pass its health check: deploy is red"
    fi
  done
}

# The health poll only shows that each service answers. This shows that the home page uses them: it must not
# report a service down. React writes "registry<!-- --> <!-- -->down", so the comments are removed before matching.
check_page() {
  local html
  html=$(curl -fsS --max-time 20 http://127.0.0.1:3000/) || die "the home page did not answer on 127.0.0.1:3000"
  html=${html//<!-- -->/}
  if grep -qE 'registry down|weather down|planner down' <<<"$html"; then
    die "the home page reports a service down: deploy is red"
  fi
  log "home page reports no service down"
}

print_exposure() {
  local unit
  for unit in "${UNITS[@]}"; do
    systemd-analyze security --no-pager "$unit.service" | tail -n 1
  done
}

prune_releases() {  # keeps the newest $KEEP_RELEASES and always the current one; removes unfinished builds
  local dir current_dir marker n=0
  local -a markers
  current_dir=$(readlink -f "$CURRENT")
  for dir in "$RELEASES"/*/; do
    dir=${dir%/}
    if [[ -d $dir && ! -f $dir/.complete ]]; then
      log "removing unfinished build $(basename "$dir")"
      rm -rf -- "$dir"
    fi
  done
  # Newest use first (the marker's time is touched on every deploy, reuse included).
  mapfile -t markers < <(find "$RELEASES" -mindepth 2 -maxdepth 2 -name .complete -printf '%T@ %p\n' | sort -rn | cut -d' ' -f2-)
  for marker in "${markers[@]}"; do
    dir=${marker%/.complete}
    n=$((n + 1))
    if (( n <= KEEP_RELEASES )) || [[ $dir == "$current_dir" ]]; then
      continue
    fi
    log "removing old release $(basename "$dir")"
    rm -rf -- "$dir"
  done
}

main() {
  local sha=${1:-} node_version release
  [[ ${EUID} -eq 0 ]] || die "run as root (the CI bootstrap uses sudo)"
  [[ $sha =~ ^[0-9a-f]{40}$ ]] || die "usage: deploy.sh <40-character commit sha>"
  check_secret PG_OWNER_PASSWORD
  check_secret PG_APP_PASSWORD
  check_settings
  exec 9>"$LOCK"
  flock -n 9 || die "another deploy is running ($LOCK)"
  release=$RELEASES/$sha

  step "Checks"
  check_disk
  [[ -d $REPO ]] || die "$REPO is missing: the CI bootstrap fetches the commit first"
  git --git-dir="$REPO" cat-file -e "$sha^{commit}" 2>/dev/null || die "commit $sha is not in $REPO"

  step "User and folders"
  ensure_user
  ensure_dirs

  step "Tools"
  ensure_docker
  ensure_uv
  node_version=$(git --git-dir="$REPO" show "$sha:services/frontend/.nvmrc" | tr -d '[:space:]')
  [[ $node_version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "services/frontend/.nvmrc is not a version"
  ensure_node "$node_version"

  step "Release $sha"
  ensure_release "$sha"

  step "PostgreSQL"
  ensure_postgres

  step "Database"
  if db_exists; then
    backup_database "$sha"
  else
    log "database $PG_DB not created yet: first deploy, nothing to back up"
  fi
  ensure_role registry_owner "$PG_OWNER_PASSWORD"
  ensure_role registry_app "$PG_APP_PASSWORD"
  if db_exists; then
    log "database $PG_DB already present"
  else
    log "installing database $PG_DB (owner registry_owner)"
    echo "CREATE DATABASE $PG_DB OWNER registry_owner;" | psql_admin
  fi
  wait_for "login as registry_owner over TCP" 60 owner_login || die "registry_owner cannot log in"

  step "Migrations and seed"
  run_migrations "$release"

  step "Service settings"
  write_env_files

  step "systemd units"
  install_units "$release"

  step "Switch and restart"
  switch_current "$release"
  restart_services

  step "Health"
  check_health
  check_page

  step "Exposure (systemd-analyze security)"
  print_exposure

  step "Releases"
  prune_releases

  printf '\ndeploy %s: done\n' "$sha"
}

main "$@"
