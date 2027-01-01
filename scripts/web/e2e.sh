#!/bin/sh
# Browser smoke: builds the client, serves a copy of the example Documents, runs web/e2e/<key>_*.spec.ts under WebKit
# (1024 x 768, touch), stops the server, and prints "WEB SMOKE <KEY> OK" for each slice that passes.
#
# A slice is a prefix and a number: s<n> (the browser slices), p<n> (Browser Parity), h<n> (Hosted Mode), l<n> (Large
# Assembly Loading, folder mode) and v<n> (Hosted Versions and Merge). Hosted specs of Large Assembly Loading are h20 and up. The key is the spec file's start: web/e2e/p1_*.spec.ts is slice p1.
#
# The h and v slices need `serve --hosted` over Postgres and an object store, with a person on every request, not the folder
# server this script starts. They are dealt to shards like any other slice, and then run by scripts/web/e2e-hosted.sh
# on a server of its own (playwright.hosted.config.ts). A new prefix that needs another kind of server gets its own
# runner the same way; playwright.serve.config.ts matches only the prefixes the folder server serves.
#
#   sh scripts/web/e2e.sh        every slice that has a spec, of every prefix (the h and v slices first, then s, p, l)
#   sh scripts/web/e2e.sh 2      only slice s2 (also S2 or s2: a bare number means an s slice)
#   sh scripts/web/e2e.sh p1     only slice p1 (also P1); prints WEB SMOKE P1 OK
#   sh scripts/web/e2e.sh --shard=2/3   only the slices of shard 2 of 3 (the CI gate runs one shard per runner)
#   sh scripts/web/e2e.sh --list        print the spec files that would run, one per line, and stop (with or
#                                       without --shard or a slice; builds and serves nothing)
#
# Shards: every slice (of every prefix) goes to exactly one shard, whole, because a slice's specs share the server's Documents. Slices
# are dealt heaviest first, each to the shard that is lightest so far (weight: the bytes of the slice's spec files,
# which tracks its run time closely enough); ties go to the lower slice and the lower shard. Every shard works the
# deal out from the same files, so a new spec or slice is picked up with no list to edit. With --shard each slice
# writes its traces to web/test-results/serve/<key> (Playwright empties its output folder at the start of a run, so
# one shared folder would keep only the last slice's); without --shard nothing changes.
#
# PW_CHROMIUM=1 adds a second pass under Chromium that is reported ("CHROMIUM <KEY> ...") and never gates.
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
    *)
      only=$(printf '%s' "$arg" | tr 'SPHVL' 'sphvl')
      case "$only" in [0-9]*) only="s$only" ;; esac
      case "$only" in
        [sphvl][0-9]*) case "${only#?}" in *[!0-9]*) echo "unknown slice $arg" >&2; exit 2 ;; esac ;;
        *) echo "unknown slice $arg" >&2; exit 2 ;;
      esac
      ;;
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
for prefix in s p h l v; do
  found=""
  for f in "$ROOT"/web/e2e/${prefix}[0-9]*_*.spec.ts; do
    [ -e "$f" ] || continue
    n=$(basename "$f" | sed -n "s/^$prefix\\([0-9][0-9]*\\)_.*/\\1/p")
    [ -n "$n" ] || continue
    [ -z "$only" ] || [ "$prefix$n" = "$only" ] || continue
    case " $found " in *" $n "*) ;; *) found="$found $n" ;; esac
  done
  [ -z "$found" ] || slices="$slices $(printf '%s\n' $found | sort -n | sed "s/^/$prefix/" | tr '\n' ' ')"
done
if [ -z "$slices" ]; then
  echo "no spec web/e2e/${only:-s<n>}_*.spec.ts" >&2
  exit 2
fi

if [ -n "$shard" ]; then
  slices=$(for k in $slices; do
    echo "$(cat "$ROOT"/web/e2e/"${k}"_*.spec.ts | wc -c) $k"
  done | awk '{ p = substr($2, 1, 1); n = substr($2, 2); print index("sphvl", p) * 100000 + n, $0 }' |
    sort -k2,2nr -k1,1n | awk -v k="$shard_n" -v s="$shard_i" '
    { best = 1; for (i = 2; i <= k; i++) if (load[i] + 0 < load[best] + 0) best = i
      load[best] += $2; if (best == s) print $1, $3 }' | sort -n | awk '{ print $2 }' | tr '\n' ' ')
  shown=$(printf '%s\n' $slices | sed 's/^s\([0-9]\)/\1/' | tr '\n' ' ')   # an s slice is shown by its number, as ever
  echo "== shard $shard_i of $shard_n: slices ${shown:-(none)}" >&2
fi

if [ -n "$list" ]; then
  for k in $slices; do
    for f in "$ROOT"/web/e2e/"${k}"_*.spec.ts; do echo "web/e2e/$(basename "$f")"; done
  done
  exit 0
fi
if [ -z "$slices" ]; then
  echo "shard $shard_i of $shard_n has no slice (more shards than slices): nothing to run"
  exit 0
fi

served=""
hosted=""
for k in $slices; do
  case "$k" in h*|v*) hosted="$hosted $k" ;; *) served="$served $k" ;; esac
done

web_build
failed=0
if [ -n "$hosted" ]; then
  # Before web_browser_fonts, so the hosted server's Python keeps the Python side's fonts, as the folder server's does.
  # shellcheck disable=SC2086  # $hosted is a list of slice keys
  FS_E2E_BUILT=1 FS_E2E_OUTPUT=${shard:+test-results/serve} sh "$ROOT/scripts/web/e2e-hosted.sh" $hosted || failed=1
fi
[ -n "$served" ] || exit "$failed"
web_serve
web_browser_fonts

cd "$ROOT/web" || exit 2
for k in $served; do
  K=$(printf '%s' "$k" | tr 'sphvl' 'SPHVL')
  echo "== slice $K under WebKit"
  out=""
  [ -z "$shard" ] || out="--output=test-results/serve/$k"
  # shellcheck disable=SC2086  # $out is empty or one word
  if npx playwright test --config playwright.serve.config.ts --project=webkit $out "e2e/${k}_"; then
    echo "WEB SMOKE $K OK"
  else
    echo "WEB SMOKE $K FAILED" >&2
    failed=1
  fi
  if [ -n "${PW_CHROMIUM:-}" ]; then
    # shellcheck disable=SC2086
    if PW_CHROMIUM=1 npx playwright test --config playwright.serve.config.ts --project=chromium ${out:+$out-chromium} "e2e/${k}_"; then
      echo "CHROMIUM $K OK (optional, not gating)"
    else
      echo "CHROMIUM $K FAILED (optional, not gating)"
    fi
  fi
done
exit "$failed"
