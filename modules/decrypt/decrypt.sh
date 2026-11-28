#!/bin/sh
# Decrypt every *.c4gh in IN into OUT (runs inside the onair/decrypt image).
# Usage: decrypt.sh <in_dir> <out_dir> <secret_key> <passphrase_file> [files glob, default *]
set -eu
IN=$1; OUT=$2; KEY=$3; PASS=$4; FILES=${5:-*}
[ -r "$KEY" ] || { echo "secret key not readable: $KEY" >&2; exit 1; }
[ -r "$PASS" ] || { echo "passphrase file not readable: $PASS" >&2; exit 1; }
mkdir -p "$OUT"
C4GH_PASSPHRASE=$(cat "$PASS"); export C4GH_PASSPHRASE
n=0
case $FILES in *.c4gh) ;; *) FILES="$FILES.c4gh" ;; esac
for f in "$IN"/$FILES; do
  [ -e "$f" ] || { echo "no files matching $FILES in $IN" >&2; exit 1; }
  name=$(basename "$f" .c4gh)
  if [ -s "$OUT/$name" ]; then echo "[decrypt] skip $name (exists)"; continue; fi
  echo "[decrypt] $name"
  crypt4gh decrypt --sk "$KEY" < "$f" > "$OUT/$name.part" 2>/dev/null
  mv "$OUT/$name.part" "$OUT/$name"
  n=$((n + 1))
done
unset C4GH_PASSPHRASE
echo "[decrypt] done: $n files"
