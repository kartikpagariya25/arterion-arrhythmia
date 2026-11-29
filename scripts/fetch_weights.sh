#!/usr/bin/env bash
# Downloads the trained ONNX weights from GitHub Release v1.0.0 into backend/app/arrhythmia/weights/ and checks
# each file against weights.sha256 before installing it. To move to a newer release, change TAG and update weights.sha256.
set -euo pipefail
REPO="kartikpagariya25/arterion-arrhythmia"
TAG="v1.0.0"
HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="$HERE/../backend/app/arrhythmia/weights"
SUMS="$HERE/../weights.sha256"
mkdir -p "$DEST"
sha256() { if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
for f in model.onnx feature_stats.json; do
  expected="$(awk -v n="$f" '$2 == n {print $1}' "$SUMS")"
  [ -n "$expected" ] || { echo "No checksum for $f in weights.sha256" >&2; exit 1; }
  echo "Downloading $f ($TAG) ..."
  curl -fL --retry 3 -o "$DEST/$f.part" "https://github.com/$REPO/releases/download/$TAG/$f"
  actual="$(sha256 "$DEST/$f.part")"
  if [ "$actual" != "$expected" ]; then
    rm -f "$DEST/$f.part"
    echo "Checksum mismatch for $f (expected $expected, got $actual). Nothing was installed." >&2
    exit 1
  fi
  mv "$DEST/$f.part" "$DEST/$f"
done
echo "Done."
