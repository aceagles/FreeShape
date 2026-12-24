#!/bin/sh
# Throwaway Postgres and SeaweedFS (S3) for the Hosted Mode smoke scripts. The pytest fixtures in
# tests/hosted_fixtures.py do the same job for tests.
#
#   eval "$(sh scripts/hosted/services.sh start)"   start both on free loopback ports, export the settings
#   sh scripts/hosted/services.sh env               print the export line of the running services again
#   sh scripts/hosted/services.sh stop              stop both and delete their data; no process is left behind
#
# `start` prints one line on stdout, everything else goes to stderr:
#   export FS_PG_DSN=... FS_S3_URL=... FS_S3_ACCESS_KEY=... FS_S3_SECRET_KEY=...
# FS_PG_DSN names an empty database called freeshape. The S3 credentials are generated per start; the bucket is the
# caller's to create (the identity is an admin).
#
# State lives in $FS_HOSTED_DIR (default ${TMPDIR:-/tmp}/fs-hosted-<uid>). `start` on a running set prints its line
# again and changes nothing. Needs initdb, pg_ctl, createdb (Postgres; found on PATH or under
# /usr/lib/postgresql/*/bin), weed and curl.
set -eu

DIR=${FS_HOSTED_DIR:-${TMPDIR:-/tmp}/fs-hosted-$(id -u)}
PG_USER=freeshape

say() { echo "services.sh: $*" >&2; }
die() { say "$*"; exit 1; }

# find_bin <name>: print a path, or die naming the binary
find_bin() {
  if p=$(command -v "$1" 2>/dev/null); then echo "$p"; return; fi
  for p in $(ls -d /usr/lib/postgresql/*/bin/"$1" 2>/dev/null | sort -r); do
    if [ -x "$p" ]; then echo "$p"; return; fi
  done
  die "the \`$1\` binary is not installed (not on PATH, not under /usr/lib/postgresql/*/bin). Dockerfile.harness installs it."
}

# port_busy <port>: succeeds if something listens on (or is connected from) it on this host
port_busy() {
  grep -qi ":$(printf '%04X' "$1") " /proc/net/tcp /proc/net/tcp6 2>/dev/null
}

# pick_ports <count>: print <count> distinct free ports, one per line
pick_ports() {
  chosen=" "
  n=0
  while [ "$n" -lt "$1" ]; do
    p=$((20000 + $(od -An -N2 -tu2 /dev/urandom | tr -d ' ') % 12000))
    case "$chosen" in *" $p "*) continue ;; esac
    if port_busy "$p"; then continue; fi
    chosen="$chosen$p "
    echo "$p"
    n=$((n + 1))
  done
}

running() {
  [ -f "$DIR/weed.pid" ] && kill -0 "$(cat "$DIR/weed.pid")" 2>/dev/null
}

do_env() {
  [ -f "$DIR/env" ] || die "no services are running (no $DIR/env)"
  cat "$DIR/env"
}

do_stop() {
  [ -d "$DIR" ] || return 0
  if [ -f "$DIR/pgdata/postmaster.pid" ]; then
    pg_ctl=$(find_bin pg_ctl)
    "$pg_ctl" -D "$DIR/pgdata" -m immediate -w -t 30 stop >&2 || true
    # pg_ctl failed: kill the postmaster itself
    if [ -f "$DIR/pgdata/postmaster.pid" ]; then
      pm=$(head -n 1 "$DIR/pgdata/postmaster.pid")
      kill -9 "$pm" 2>/dev/null || true
    fi
  fi
  if [ -f "$DIR/weed.pid" ]; then
    pid=$(cat "$DIR/weed.pid")
    # weed can hang on SIGTERM and holds nothing worth saving: ask, wait two seconds, then kill
    kill "$pid" 2>/dev/null || true
    i=0
    while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 20 ]; do sleep 0.1; i=$((i + 1)); done
    kill -9 "$pid" 2>/dev/null || true
  fi
  rm -rf "$DIR"
}

do_start() {
  if running; then do_env; return; fi
  do_stop  # clear leftovers of a dead set
  initdb=$(find_bin initdb)
  pg_ctl=$(find_bin pg_ctl)
  createdb=$(find_bin createdb)
  weed=$(find_bin weed)
  find_bin curl >/dev/null

  mkdir -p "$DIR"
  chmod 700 "$DIR"
  trap 'say "start failed; stopping what was started"; do_stop' EXIT

  set -- $(pick_ports 9)
  pg_port=$1 master=$2 master_grpc=$3 volume=$4 volume_grpc=$5 filer=$6 filer_grpc=$7 s3=$8 s3_grpc=$9

  # --- Postgres
  "$initdb" -D "$DIR/pgdata" -U "$PG_USER" -A trust -E UTF8 --locale=C.UTF-8 --no-sync >&2 \
    || die "initdb failed"
  "$pg_ctl" -D "$DIR/pgdata" -l "$DIR/postgres.log" -w -t 90 \
    -o "-p $pg_port -c listen_addresses=127.0.0.1 -c unix_socket_directories=$DIR -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=50" \
    start >&2 </dev/null || { tail -n 25 "$DIR/postgres.log" >&2; die "pg_ctl start failed"; }
  "$createdb" -h 127.0.0.1 -p "$pg_port" -U "$PG_USER" freeshape >&2 || die "createdb failed"

  # --- SeaweedFS
  access_key="AK$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n' | tr 'a-f' 'A-F')"
  secret_key=$(od -An -N20 -tx1 /dev/urandom | tr -d ' \n')
  mkdir "$DIR/weed" "$DIR/weedlog" "$DIR/sock"
  printf '{"identities": [{"name": "freeshape", "credentials": [{"accessKey": "%s", "secretKey": "%s"}], "actions": ["Admin", "Read", "Write", "List", "Tagging"]}]}\n' \
    "$access_key" "$secret_key" > "$DIR/s3.json"
  # logs and unix sockets go under $DIR, not /tmp, so stop leaves nothing behind
  nohup "$weed" -logdir="$DIR/weedlog" server -dir="$DIR/weed" -ip=127.0.0.1 -ip.bind=127.0.0.1 \
    -master.port="$master" -master.port.grpc="$master_grpc" \
    -volume.port="$volume" -volume.port.grpc="$volume_grpc" -volume.max=0 -volume.minFreeSpace=1 \
    -master.volumeSizeLimitMB=32 -master.defaultReplication=000 \
    -filer -filer.port="$filer" -filer.port.grpc="$filer_grpc" \
    -s3 -s3.port="$s3" -s3.port.grpc="$s3_grpc" -s3.port.iceberg=0 -s3.port.lance=0 \
    -s3.config="$DIR/s3.json" -filer.localSocket="$DIR/sock/filer" -s3.localSocket="$DIR/sock/s3" \
    -grpc.localSocketDir="$DIR/sock" \
    >"$DIR/weed.log" 2>&1 </dev/null &
  echo $! > "$DIR/weed.pid"
  i=0
  until curl -s -o /dev/null -m 2 "http://127.0.0.1:$s3/status"; do
    i=$((i + 1))
    if [ "$i" -gt 180 ] || ! running; then
      tail -n 25 "$DIR/weed.log" >&2
      die "weed did not come up"
    fi
    sleep 0.5
  done

  printf 'export FS_PG_DSN=%s FS_S3_URL=%s FS_S3_ACCESS_KEY=%s FS_S3_SECRET_KEY=%s\n' \
    "postgresql://$PG_USER@127.0.0.1:$pg_port/freeshape" "http://127.0.0.1:$s3" "$access_key" "$secret_key" \
    > "$DIR/env"
  trap - EXIT
  do_env
}

case "${1:-}" in
  start) do_start ;;
  stop) do_stop ;;
  env) do_env ;;
  *) echo "usage: sh scripts/hosted/services.sh start|stop|env" >&2; exit 2 ;;
esac
