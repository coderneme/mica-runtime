#!/bin/sh
# From the project root: sh scripts/verify.sh [source|prebuilt] [NEW_MEASUREMENTS_DIR]
set -eu
cd "$(dirname "$0")/.."
case "$#" in 0) mode=source;; 1|2) mode=$1;; *) exit 2;; esac
out=""
if [ "$#" -eq 2 ]; then
    out=$2
    mkdir -- "$out"
fi
measure() {
    if [ -n "$out" ]; then
        (set -C; python3 "scripts/$1.py" > "$out/$2.json")
        cat "$out/$2.json"
    else
        python3 "scripts/$1.py"
    fi
}
case "$mode" in
  source)
    cargo fmt --all --check
    cargo clippy --locked --all-targets -- -D warnings
    cargo test --locked
    python3 scripts/notices.py | cmp - THIRD_PARTY_NOTICES.txt
    cargo build --locked --release --bin mica --example control
    MICA_BIN="$PWD/target/release/mica"
    MICA_CONTROL="$PWD/target/release/examples/control"
    ;;
  prebuilt)
    case "$(uname -s)-$(uname -m)" in
      Darwin-arm64) host=macos-arm64;;
      Linux-x86_64) host=linux-x86_64;;
      *) echo 'No included binary for this host. Run source verification.' >&2; exit 2;;
    esac
    MICA_BIN="$PWD/bin/$host/mica"
    MICA_CONTROL="$PWD/bin/$host/control"
    python3 - "$host" <<'PY'
import hashlib, sys
from pathlib import Path
records = {line.split("  ",1)[1]: line.split("  ",1)[0]
           for line in Path("SHA256SUMS").read_text().splitlines()}
for binary in ["mica","control"]:
    path = Path("bin") / sys.argv[1] / binary
    if hashlib.sha256(path.read_bytes()).hexdigest() != records[str(path)]:
        sys.exit(f"Checksum mismatch for {path}")
PY
    ;;
  *) echo 'Use source or prebuilt' >&2; exit 2;;
esac
export MICA_BIN MICA_CONTROL
uname -sm
"$MICA_BIN" --version
"$MICA_BIN" check examples/triage.mica
python3 tests/readme.py
if [ -f tests/pilot_metrics.py ]; then python3 tests/pilot_metrics.py; fi
python3 tests/scheduling.py
python3 tests/storage.py
measure storage_trial storage
python3 tests/acceptance.py
measure contention contention
measure benchmark benchmark
if [ -n "$out" ]; then
    (set -C; python3 scripts/summarize.py "$out" "$MICA_BIN" > "$out/summary.json")
    cat "$out/summary.json"
fi
