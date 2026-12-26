#!/bin/sh
# Strict Linux integration runner. This is never a daily check.
set -eu
cd "$(dirname "$0")/.."
if [ "${1-}" != --extended ]; then
  echo 'Strict Linux verification requires explicit opt-in. Review the extended suite first.' >&2
  exit 2
fi
shift
if [ "$(uname -s)" != Linux ]; then
  echo 'This script requires a Linux worker. For local tests use sh scripts/verify.sh.' >&2
  exit 2
fi
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo 'Usage: sh scripts/cloud.sh --extended NEW_REPORT_DIR [source|prebuilt]' >&2
  exit 2
fi
out=$1
mode=source
if [ "$#" -ge 2 ]; then mode=$2; fi
case "$mode" in source|prebuilt) ;; *) echo 'Use source or prebuilt' >&2; exit 2;; esac
mkdir -- "$out"
printf '%s\n' running > "$out/status"
trap 'printf "%s\n" failed > "$out/status"' EXIT
export MICA_REQUIRE_SOCKET=1
{
  date -u '+%Y-%m-%dT%H:%M:%SZ'
  uname -smr
  python3 -V
  if [ "$mode" = source ]; then rustc -V; cargo -V; fi
  printf 'mode=%s\n' "$mode"
  sha256sum Cargo.toml Cargo.lock src/*.rs src/stream/*.rs scripts/*.py scripts/*.sh tests/*.py examples/*.*
} > "$out/host.txt"
if sh scripts/verify.sh --extended "$mode" "$out/measurements" > "$out/verify.log" 2>&1; then
    cat "$out/verify.log"
    (cd "$out" && sha256sum host.txt verify.log measurements/*.json > SHA256SUMS)
    trap - EXIT
    printf '%s\n' passed > "$out/status"
else
    cat "$out/verify.log" >&2
    printf '%s\n' failed > "$out/status"
    exit 1
fi
