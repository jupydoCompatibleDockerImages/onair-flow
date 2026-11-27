#!/usr/bin/env bash
# Module: decrypt (optional step — only for Crypt4GH-encrypted EGA data)
# Decrypts every *.c4gh in IN_DIR into OUT_DIR (strips the .c4gh suffix).
# Usage: decrypt.sh <in_dir> <out_dir> <secret_key> <passphrase_file>
set -euo pipefail

IN_DIR=$(realpath "$1"); OUT_DIR=$(realpath -m "$2")
KEY=$(realpath "$3"); PASS=$(realpath "$4")
IMAGE=${C4GH_IMAGE:-lvarin/crypt4gh:latest}

for f in "$IN_DIR" "$KEY" "$PASS"; do [[ -e "$f" ]] || { echo "[decrypt] missing: $f" >&2; exit 1; }; done
mkdir -p "$OUT_DIR"

shopt -s nullglob
files=("$IN_DIR"/*.c4gh)
(( ${#files[@]} )) || { echo "[decrypt] no *.c4gh in $IN_DIR" >&2; exit 1; }

# All files in parallel; a .done marker is written only after the gzip integrity check passes.
one() {
  local name=$1
  [[ -f "$OUT_DIR/$name.done" ]] && { echo "[decrypt] skip (done) $name"; return 0; }
  echo "[decrypt] $name"
  docker run --rm --user "$(id -u):$(id -g)" \
    -v "$IN_DIR":/in:ro -v "$OUT_DIR":/out \
    -v "$KEY":/secrets/key:ro -v "$PASS":/secrets/pass:ro \
    --entrypoint sh "$IMAGE" -c \
    'C4GH_PASSPHRASE=$(cat /secrets/pass) crypt4gh decrypt --sk /secrets/key < "/in/$1.c4gh" > "/out/$1.part" 2>/dev/null && mv "/out/$1.part" "/out/$1"' \
    _ "$name" || { echo "[decrypt] failed: $name" >&2; return 1; }
  gzip -t "$OUT_DIR/$name" || { echo "[decrypt] corrupted output: $name" >&2; return 1; }
  touch "$OUT_DIR/$name.done"
}
pids=()
for f in "${files[@]}"; do one "$(basename "$f" .c4gh)" & pids+=($!); done
rc=0; for p in "${pids[@]}"; do wait "$p" || rc=1; done
(( rc == 0 )) || exit 1
rm -f "$OUT_DIR"/*.done
echo "[decrypt] done: ${#files[@]} files"
