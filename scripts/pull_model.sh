#!/usr/bin/env bash
# Download a GGUF from Docker Hub's `ai/` models through Google's public mirror. No account needed.
#   scripts/pull_model.sh ai/qwen3.5 4b-q4_K_M models/qwen3.5-4b.gguf
set -euo pipefail
repo=$1 tag=$2 out=$3
reg=${REGISTRY:-https://mirror.gcr.io}
digest=$(curl -fsS -H "Accept: application/vnd.oci.image.manifest.v1+json" "$reg/v2/$repo/manifests/$tag" |
  python3 -c "import sys,json;print(max(json.load(sys.stdin)['layers'],key=lambda l:l['size'])['digest'])")
mkdir -p "$(dirname "$out")"
curl -fL --retry 4 "$reg/v2/$repo/blobs/$digest" -o "$out"
echo "${digest#sha256:}  $out" | sha256sum -c -
