#!/bin/sh
# Hosted browser smoke: builds the client, starts Postgres and SeaweedFS (scripts/hosted/services.sh), runs
# `freeshape serve --hosted` over them in dev identity mode (FREESHAPE_TEST=1: X-Dev-Person names the person), runs
# web/e2e/h<n>_*.spec.ts (Hosted Mode) and v<n>_*.spec.ts (Hosted Versions and Merge) under WebKit (1024 x 768, touch),
# and prints "WEB SMOKE H<n> OK" or "WEB SMOKE V<n> OK" for each slice that passes.
#
#   sh scripts/web/e2e-hosted.sh        every slice that has an h<n>_ or v<n>_ spec
#   sh scripts/web/e2e-hosted.sh 0      only slice h0 (also H0 or h0)
#   sh scripts/web/e2e-hosted.sh v1       only slice v1 (also V1)
#   sh scripts/web/e2e-hosted.sh 0 2    slices 0 and 2, on one server
#
# scripts/web/e2e.sh runs this script for the h and v slices it is asked for or its shard holds (the CI gate reaches
# these specs that way), with FS_E2E_BUILT=1 (the client is built already: do not build it again) and, under --shard,
# FS_E2E_OUTPUT=test-results/serve (slice h<n> writes its traces to that folder's h<n>, beside the other slices').
#
# A spec makes one browser context per person with asPerson (web/e2e/hosted.ts). The database is empty and the server
# is the only one: a spec makes the Documents and people it needs. Exit 0 only if every slice run passed. Runs in the gate image with no network (the repo
# mounted, web/node_modules installed on the runner). On exit, failure or interrupt it stops the browser, serve,
# Postgres and weed and deletes their data; none is left behind.
ROOT=$(cd "$(dirname "$0")/../.." && pwd)

only=""
for arg in "$@"; do
  case "$arg" in
    -*) echo "unknown option $arg" >&2; exit 2 ;;
    *)
      k=$(printf '%s' "$arg" | tr 'HV' 'hv')
      case "$k" in [0-9]*) k="h$k" ;; esac
      case "$k" in [hv][0-9]*) ;; *) echo "unknown slice $arg" >&2; exit 2 ;; esac
      case "${k#?}" in *[!0-9]*) echo "unknown slice $arg" >&2; exit 2 ;; esac
      only="$only $k"
      ;;
  esac
done

slices=""
for f in "$ROOT"/web/e2e/[hv][0-9]*_*.spec.ts; do
  [ -e "$f" ] || continue
  k=$(basename "$f" | sed -n 's/^\([hv][0-9][0-9]*\)_.*/\1/p')
  [ -n "$k" ] || continue
  case "$only" in '') ;; *" $k "* | *" $k") ;; *) continue ;; esac
  case " $slices " in *" $k "*) ;; *) slices="$slices $k" ;; esac
done
slices=$(printf '%s\n' $slices | sort -k1.1,1.1 -k1.2n | tr '\n' ' ')
if [ -z "$slices" ]; then
  echo "no spec web/e2e/h<n>_*.spec.ts or v<n>_*.spec.ts for slice${only:- <n>}" >&2
  exit 2
fi

WORK=""
SERVE_PID=""
PW_PID=""
STARTED_SERVICES=""
# Services live in their own folder, so a run beside another one (or a dev's own services) does not stop theirs.
FS_HOSTED_DIR=""

# kill_tree <pid> <signal>: signal a process and every descendant, children first
kill_tree() {
  for child in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$child" "$2"; done
  kill "-$2" "$1" 2>/dev/null
}

# stop_tree <pid>: ask, wait two seconds, then kill, and reap
stop_tree() {
  [ -n "$1" ] || return 0
  kill_tree "$1" TERM
  n=0
  while kill -0 "$1" 2>/dev/null && [ "$n" -lt 20 ]; do sleep 0.1; n=$((n + 1)); done
  kill_tree "$1" KILL
  wait "$1" 2>/dev/null
}

cleanup() {
  status=$?
  trap - EXIT INT TERM
  stop_tree "$PW_PID"
  stop_tree "$SERVE_PID"
  if [ -n "$STARTED_SERVICES" ]; then
    FS_HOSTED_DIR="$FS_HOSTED_DIR" sh "$ROOT/scripts/hosted/services.sh" stop >/dev/null 2>&1
  fi
  [ -z "$WORK" ] || rm -rf "$WORK"
  [ -z "$FS_HOSTED_DIR" ] || rm -rf "$FS_HOSTED_DIR"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [ ! -d "$ROOT/web/node_modules" ]; then
  echo "web/node_modules is missing: run 'npm --prefix web ci' first" >&2
  exit 2
fi
if [ -z "${FS_E2E_BUILT:-}" ]; then
  echo "== building the client"
  log=$(mktemp) || exit 2
  if ! npm --prefix "$ROOT/web" run build >"$log" 2>&1; then
    cat "$log" >&2
    rm -f "$log"
    echo "client build failed" >&2
    exit 1
  fi
  rm -f "$log"
fi

# Python: $FS_PYTHON if set; else the gate image's fs_py (OCP defaults to the 8.x venv); else python3.
if [ -n "${FS_PYTHON:-}" ]; then
  py="$FS_PYTHON"
elif command -v fs_py >/dev/null 2>&1; then
  OCP=${OCP:-ocp8.0.1.1.0}
  export OCP
  py=fs_py
else
  py=python3
fi

WORK=$(mktemp -d) || exit 2
FS_HOSTED_DIR="$WORK/services"
export FS_HOSTED_DIR
echo "== starting Postgres and SeaweedFS"
STARTED_SERVICES=1
if ! env=$(sh "$ROOT/scripts/hosted/services.sh" start); then
  echo "the hosted services did not start" >&2
  exit 1
fi
eval "$env"

# The bucket is ours to make (services.sh says so); the server needs it before it opens a Document.
bucket=fs-e2e
if ! (cd "$ROOT" && PYTHONDONTWRITEBYTECODE=1 $py -c '
import sys, boto3
from botocore.config import Config
url, key, secret, bucket = sys.argv[1:]
boto3.client("s3", endpoint_url=url, aws_access_key_id=key, aws_secret_access_key=secret, region_name="us-east-1",
             config=Config(s3={"addressing_style": "path"})).create_bucket(Bucket=bucket)
' "$FS_S3_URL" "$FS_S3_ACCESS_KEY" "$FS_S3_SECRET_KEY" "$bucket"); then
  echo "could not make the bucket" >&2
  exit 1
fi

mkdir -p "$WORK/data" || exit 2
printf '[identity]\nmode = "dev"\n' >"$WORK/hosted.toml"
echo "== starting freeshape serve --hosted (dev identity)"
# Slice 24 (Import job and chunked upload) needs the server's two test seams (FREESHAPE_TEST=1 only): each upload goes up in 3
# chunks (FS_UPLOAD_SPLIT, freeshape/uploads.py) and a done Import job waits 12 s, still running, before it lands
# (FS_IMPORT_JOB_DELAY, freeshape/importjob.py), so a second person can act while it runs. Other slices do not get them.
split=""
delay=""
case " $slices " in *" h24 "*) split=3; delay=12 ;; esac
FS_MESH_LOG="$WORK/meshes.log"   # the server's record of the mesh blocks it served (serve.py FREESHAPE_MESH_LOG), for the h22 spec
export FS_MESH_LOG
(cd "$ROOT" && FS_UPLOAD_SPLIT="$split" FS_IMPORT_JOB_DELAY="$delay" FREESHAPE_MESH_LOG="$FS_MESH_LOG" FS_S3_KEY="$FS_S3_ACCESS_KEY" FS_S3_SECRET="$FS_S3_SECRET_KEY" FREESHAPE_TEST=1 PYTHONDONTWRITEBYTECODE=1 \
  exec $py -m freeshape serve --hosted --db "$FS_PG_DSN" --blobs "$FS_S3_URL/$bucket" \
  --hosted-config "$WORK/hosted.toml" --data-dir "$WORK/data" --port 0) >"$WORK/serve.log" 2>&1 &
SERVE_PID=$!
n=0
port=""
while [ "$n" -lt 600 ]; do
  port=$(sed -n 's/^FREESHAPE_SERVE_READY port=\([0-9][0-9]*\).*/\1/p' "$WORK/serve.log" | head -n 1)
  [ -n "$port" ] && break
  kill -0 "$SERVE_PID" 2>/dev/null || break
  sleep 0.1
  n=$((n + 1))
done
if [ -z "$port" ]; then
  echo "freeshape serve --hosted did not become ready; its output:" >&2
  cat "$WORK/serve.log" >&2
  exit 1
fi
FS_BASE_URL="http://127.0.0.1:$port"
export FS_BASE_URL
echo "== serving at $FS_BASE_URL"

# The browser needs its own fonts (see web_browser_fonts in scripts/web/common.sh).
if [ -f /opt/browser-fonts.conf ]; then
  FONTCONFIG_FILE=/opt/browser-fonts.conf
  export FONTCONFIG_FILE
fi

failed=0
cd "$ROOT/web" || exit 2
for k in $slices; do
  K=$(printf '%s' "$k" | tr 'hv' 'HV')
  echo "== slice $K under WebKit"
  # In the background and waited for, so an interrupt reaches the trap at once and cleanup can stop the browser.
  out=""
  [ -z "${FS_E2E_OUTPUT:-}" ] || out="--output=$FS_E2E_OUTPUT/$k"
  # shellcheck disable=SC2086  # $out is empty or one word
  npx playwright test --config playwright.hosted.config.ts --project=webkit $out "e2e/${k}_" &
  PW_PID=$!
  if wait "$PW_PID"; then
    echo "WEB SMOKE $K OK"
  else
    echo "WEB SMOKE $K FAILED" >&2
    failed=1
  fi
  PW_PID=""
done
exit "$failed"
