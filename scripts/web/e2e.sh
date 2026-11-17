#!/bin/sh
# Browser smoke: builds the client, serves a copy of the example Documents, runs web/e2e/s<n>_*.spec.ts under WebKit
# (1024 x 768, touch), stops the server, and prints "WEB SMOKE S<n> OK" for each slice that passes.
#
#   sh scripts/web/e2e.sh        every slice that has a spec
#   sh scripts/web/e2e.sh 2      only slice 2 (also S2 or s2)
#   sh scripts/web/e2e.sh --shard=2/3   only the slices of shard 2 of 3 (the CI gate runs one shard per runner)
#   sh scripts/web/e2e.sh --list        print the spec files that would run, one per line, and stop (with or
#                                       without --shard or a slice; builds and serves nothing)
#
# Shards: every slice goes to exactly one shard, whole, because a slice's specs share the server's Documents. Slices
# are dealt heaviest first, each to the shard that is lightest so far (weight: the bytes of the slice's spec files,
# which tracks its run time closely enough); ties go to the lower slice and the lower shard. Every shard works the
# deal out from the same files, so a new spec or slice is picked up with no list to edit. With --shard each slice
# writes its traces to web/test-results/serve/s<n> (Playwright empties its output folder at the start of a run, so
# one shared folder would keep only the last slice's); without --shard nothing changes.
#
# PW_CHROMIUM=1 adds a second pass under Chromium that is reported ("CHROMIUM S<n> ...") and never gates.
# Exit 0 only if every slice run passed. Runs in the gate image with no network (the repo mounted, web/node_modules
# installed on the runner); the server and any browser are stopped on exit, failure or interrupt.
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
. "$ROOT/scripts/web/common.sh"

only=""
shard=""
list=""
for arg in "$@"; do
  case "$arg" in
    --shard=*) shard=${arg#--shard=} ;;
    --list) list=1 ;;
    -*) echo "unknown option $arg" >&2; exit 2 ;;
    *) only=$(printf '%s' "$arg" | tr -d 'Ss') ;;
  esac
done
shard_i=""
shard_n=""
if [ -n "$shard" ]; then
  if [ -n "$only" ]; then
    echo "give a slice or --shard, not both" >&2
    exit 2
  fi
  shard_i=${shard%%/*}
  shard_n=${shard#*/}
  case "$shard_i$shard_n" in *[!0-9]*) shard_i="" ;; esac
  if [ "$shard" != "$shard_i/$shard_n" ] || [ -z "$shard_i" ] || [ -z "$shard_n" ] ||
    [ "$shard_i" -lt 1 ] || [ "$shard_i" -gt "$shard_n" ]; then
    echo "--shard wants i/n with 1 <= i <= n, got '$shard'" >&2
    exit 2
  fi
fi

slices=""
for f in "$ROOT"/web/e2e/s[0-9]*_*.spec.ts; do
  [ -e "$f" ] || continue
  n=$(basename "$f" | sed -n 's/^s\([0-9][0-9]*\)_.*/\1/p')
  [ -n "$n" ] || continue
  [ -z "$only" ] || [ "$n" = "$only" ] || continue
  case " $slices " in *" $n "*) ;; *) slices="$slices $n" ;; esac
done
slices=$(printf '%s\n' $slices | sort -n | tr '\n' ' ')
if [ -z "$slices" ]; then
  echo "no spec web/e2e/s${only:-<n>}_*.spec.ts" >&2
  exit 2
fi

if [ -n "$shard" ]; then
  slices=$(for n in $slices; do
    echo "$(cat "$ROOT"/web/e2e/s"${n}"_*.spec.ts | wc -c) $n"
  done | sort -k1,1nr -k2,2n | awk -v k="$shard_n" -v s="$shard_i" '
    { best = 1; for (i = 2; i <= k; i++) if (load[i] + 0 < load[best] + 0) best = i
      load[best] += $1; if (best == s) print $2 }' | sort -n | tr '\n' ' ')
  echo "== shard $shard_i of $shard_n: slices ${slices:-(none)}" >&2
fi

if [ -n "$list" ]; then
  for n in $slices; do
    for f in "$ROOT"/web/e2e/s"${n}"_*.spec.ts; do echo "web/e2e/$(basename "$f")"; done
  done
  exit 0
fi
if [ -z "$slices" ]; then
  echo "shard $shard_i of $shard_n has no slice (more shards than slices): nothing to run"
  exit 0
fi

web_build
web_serve
web_browser_fonts

failed=0
cd "$ROOT/web" || exit 2
for n in $slices; do
  echo "== slice S$n under WebKit"
  out=""
  [ -z "$shard" ] || out="--output=test-results/serve/s$n"
  # shellcheck disable=SC2086  # $out is empty or one word
  if npx playwright test --config playwright.serve.config.ts --project=webkit $out "e2e/s${n}_"; then
    echo "WEB SMOKE S$n OK"
  else
    echo "WEB SMOKE S$n FAILED" >&2
    failed=1
  fi
  if [ -n "${PW_CHROMIUM:-}" ]; then
    # shellcheck disable=SC2086
    if PW_CHROMIUM=1 npx playwright test --config playwright.serve.config.ts --project=chromium ${out:+$out-chromium} "e2e/s${n}_"; then
      echo "CHROMIUM S$n OK (optional, not gating)"
    else
      echo "CHROMIUM S$n FAILED (optional, not gating)"
    fi
  fi
done
exit "$failed"
