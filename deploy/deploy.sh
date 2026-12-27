#!/usr/bin/env bash
# Deploys the AgroPilot stack to this EC2 instance with Docker Compose. CI runs it (the deploy job) as root, from the
# copy of this file in the commit being deployed. The images come from Docker Hub, tagged with that commit's sha.
#
#   deploy.sh <40-character commit sha>     needs in the environment: PG_OWNER_PASSWORD and PG_APP_PASSWORD
#                                          (secrets), AWS_S3_BUCKET, AWS_REGION and AWS_S3_BUCKET_OWNER (variables)
#
# Every step is safe to repeat: it checks first and prints "installing X" or "X already present", or it writes the same
# result again. There is no automatic rollback: re-run an older green deploy to go back. The one-time move from the old
# systemd setup runs only while its parts still exist.
set -Eeuo pipefail
trap 'echo "deploy.sh: failed at line $LINENO (exit $?)" >&2' ERR

ROOT=/opt/agropilot
STACK=$ROOT/stack                # compose.yaml, deploy/postgres/init-roles.sh, and the .env files (root only)
BACKUPS=$ROOT/backups
LOCK=/var/lock/agropilot-deploy.lock
MIN_FREE_BYTES=$((2 * 1024 * 1024 * 1024))
KEEP_BACKUPS=7
RAW=https://raw.githubusercontent.com/MaorRCohen/ArgoPilot   # public repo: the files are read at the commit's sha
DOCKERHUB_USER=maorrcohen
OPEN_METEO_URL=https://api.open-meteo.com/v1/forecast
OLD_PG=agropilot-postgres        # the old hand-run PostgreSQL 16 container. Its volume agropilot-pgdata is never touched
OLD_UNITS=(agropilot-registry agropilot-weather agropilot-planner agropilot-frontend registry)

step() { printf '\n== %s\n' "$*"; }
log() { printf '   %s\n' "$*"; }
die() { printf 'deploy.sh: %s\n' "$*" >&2; exit 1; }
dc() { docker compose -p agropilot -f "$STACK/compose.yaml" "$@"; }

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

# A password goes into a URL and into a .env file, so only characters that need no escaping are allowed.
check_secret() {
  local name=$1 value
  value=${!name:-}
  [[ -n $value ]] || die "$name is not set (GitHub environment secret, see README)"
  [[ $value =~ ^[A-Za-z0-9._~-]+$ ]] || die "$name has characters outside A-Z a-z 0-9 . _ ~ -"
}

# The photo bucket settings are repository variables (not secrets), passed in by the CI deploy job.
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
  ensure_compose_plugin
}

# The compose plugin comes from Docker's own apt repository. Its package has no dependencies, so it does not
# replace the docker.io engine above.
ensure_compose_plugin() {
  local key=/etc/apt/keyrings/docker.asc list=/etc/apt/sources.list.d/docker.list
  if [[ $(dpkg-query -W -f='${Status}' docker-compose-plugin 2>/dev/null || true) == "install ok installed" ]]; then
    log "docker compose plugin already present"
    return
  fi
  log "installing docker-compose-plugin from Docker's official repository"
  install -m 0755 -d /etc/apt/keyrings
  if [[ ! -s $key ]]; then
    curl -fsSL --proto '=https' --tlsv1.2 -o "$key" https://download.docker.com/linux/ubuntu/gpg
    chmod a+r "$key"
  fi
  local codename
  # shellcheck disable=SC1091  # /etc/os-release is a system file on the instance, read when the script runs
  codename=$(. /etc/os-release && echo "$VERSION_CODENAME")
  printf 'deb [arch=%s signed-by=%s] https://download.docker.com/linux/ubuntu %s stable\n' \
    "$(dpkg --print-architecture)" "$key" "$codename" > "$list"
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q docker-compose-plugin
}

ensure_dirs() {
  local dir
  for dir in "$STACK/deploy/postgres" "$STACK/services/registry-service" "$STACK/services/weather-service" "$BACKUPS"; do
    if [[ -d $dir ]]; then
      log "$dir already present"
    else
      log "installing $dir"
      mkdir -p "$dir"
    fi
  done
  chmod 700 "$BACKUPS"
}

# The two files compose needs, read from the public repo at the commit. No checkout of the code on the instance.
fetch_stack() {  # $1 = commit sha
  local sha=$1 file tmp
  for file in compose.yaml deploy/postgres/init-roles.sh; do
    tmp=$(mktemp)
    log "downloading $file at $sha"
    curl -fsS --proto '=https' --tlsv1.2 --max-time 60 -o "$tmp" "$RAW/$sha/$file"
    install -m 0644 "$tmp" "$STACK/$file"
    rm -f "$tmp"
  done
  chmod 0755 "$STACK/deploy/postgres/init-roles.sh"
}

write_env() {  # $1 = destination; the content comes from stdin. Written from scratch: root only, mode 600
  local dest=$1 tmp
  tmp=$(mktemp "$(dirname "$dest")/.env.XXXXXX")
  cat > "$tmp"
  chmod 600 "$tmp"
  mv -f "$tmp" "$dest"
  log "wrote $dest"
}

write_settings() {  # $1 = commit sha. Compose reads the root .env, and each service's env_file (required: false)
  local sha=$1
  write_env "$STACK/.env" <<EOF
POSTGRES_PASSWORD=$PG_OWNER_PASSWORD
REGISTRY_APP_PASSWORD=$PG_APP_PASSWORD
DOCKERHUB_USER=$DOCKERHUB_USER
IMAGE_TAG=$sha
EOF
  write_env "$STACK/services/registry-service/.env" <<EOF
AWS_S3_BUCKET=$AWS_S3_BUCKET
AWS_REGION=$AWS_REGION
AWS_S3_BUCKET_OWNER=$AWS_S3_BUCKET_OWNER
EOF
  write_env "$STACK/services/weather-service/.env" <<EOF
OPEN_METEO_BASE_URL=$OPEN_METEO_URL
EOF
}

# One-time move from the old setup: the systemd units and the hand-run PostgreSQL 16 container. Each part is skipped
# once it is gone. The units stop first, so the dump is the last state of the old data. Compose needs ports 8000-8002
# and 3000, so this runs before compose starts anything.
migrate_old_setup() {
  local unit stamp file changed=0
  for unit in "${OLD_UNITS[@]}"; do
    if systemctl cat "$unit.service" >/dev/null 2>&1; then
      log "stopping, disabling and removing $unit.service"
      systemctl disable --now "$unit.service" >/dev/null 2>&1 || true
      rm -f "/etc/systemd/system/$unit.service"
      changed=1
    fi
  done
  if (( changed )); then
    systemctl daemon-reload
    log "daemon-reload"
  else
    log "old systemd units already removed"
  fi

  if docker container inspect "$OLD_PG" >/dev/null 2>&1; then
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    file=$BACKUPS/pre-compose-pg16-$stamp.dump   # not pruned: the only copy of the old data
    if [[ $(docker inspect -f '{{.State.Running}}' "$OLD_PG") != true ]]; then
      log "starting $OLD_PG for the dump"
      docker start "$OLD_PG" >/dev/null
    fi
    wait_for "$OLD_PG accepts connections" 120 docker exec "$OLD_PG" pg_isready -U postgres -d registry \
      || die "$OLD_PG is not ready for the dump"
    log "dumping registry from $OLD_PG to $file"
    (umask 077; docker exec "$OLD_PG" pg_dump -U postgres -d registry -Fc > "$file.tmp")
    [[ -s $file.tmp ]] || die "the dump is empty: $OLD_PG is kept"
    mv "$file.tmp" "$file"
    log "stopping and removing container $OLD_PG (its volume agropilot-pgdata is kept)"
    docker stop "$OLD_PG" >/dev/null
    docker rm "$OLD_PG" >/dev/null
  else
    log "container $OLD_PG already removed"
  fi
}

# Backs up registry before the migrations, but only when it has tables. The first deploy has none.
backup_database() {  # $1 = commit sha. Keeps the newest $KEEP_BACKUPS
  local sha=$1 tables stamp file old
  local -a backups
  tables=$(dc exec -T db psql -U registry_owner -d registry -Atc \
    "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
  [[ $tables =~ ^[0-9]+$ ]] || die "could not count the tables in registry"
  if (( tables == 0 )); then
    log "registry has no tables yet: first deploy, nothing to back up"
    return
  fi
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  file=$BACKUPS/registry-$stamp-$sha.dump
  log "backing up registry before the migrations: $file"
  (umask 077; dc exec -T db pg_dump -U registry_owner -d registry -Fc > "$file.tmp")
  mv "$file.tmp" "$file"
  # Newest first; everything from the KEEP_BACKUPS+1-th on is removed.
  mapfile -t backups < <(find "$BACKUPS" -maxdepth 1 -name 'registry-*.dump' -printf '%T@ %p\n' | sort -rn | cut -d' ' -f2-)
  for old in "${backups[@]:KEEP_BACKUPS}"; do
    log "removing old backup $old"
    rm -f -- "$old"
  done
}

# The home page must not report a service down. React writes "registry<!-- --> <!-- -->down", so the comments are
# removed before matching.
check_page() {
  local html
  html=$(curl -fsS --max-time 20 http://127.0.0.1:3000/) || die "the home page did not answer on 127.0.0.1:3000"
  html=${html//<!-- -->/}
  if grep -qE 'registry down|weather down|planner down' <<<"$html"; then
    die "the home page reports a service down: deploy is red"
  fi
  log "home page reports no service down"
}

main() {
  local sha=${1:-}
  [[ ${EUID} -eq 0 ]] || die "run as root (the CI deploy job uses sudo)"
  [[ $sha =~ ^[0-9a-f]{40}$ ]] || die "usage: deploy.sh <40-character commit sha>"
  check_secret PG_OWNER_PASSWORD
  check_secret PG_APP_PASSWORD
  check_settings
  exec 9>"$LOCK"
  flock -n 9 || die "another deploy is running ($LOCK)"

  step "Checks"
  check_disk

  step "Docker"
  ensure_docker

  step "Stack at $sha"
  ensure_dirs
  fetch_stack "$sha"
  write_settings "$sha"

  step "Images"
  dc pull

  step "Old setup (one time)"
  migrate_old_setup

  step "Database"
  dc up -d --wait --wait-timeout 180 db
  backup_database "$sha"

  step "Migrations and seed"
  dc run --rm registry python setup_db.py

  step "Services"
  dc up -d --wait --wait-timeout 180

  step "Home page"
  check_page

  printf '\ndeploy %s: done\n' "$sha"
}

main "$@"
